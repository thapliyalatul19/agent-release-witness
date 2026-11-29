# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""The shared recorder, its reader, and ``arw record``."""
import json
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from agent_release_witness import recorder as rec_module
from agent_release_witness.cli import main
from agent_release_witness.events import EventsError, load_events, parse_events
from agent_release_witness.recorder import FORMAT, Recorder

REPO = Path(__file__).resolve().parent.parent
PACK = REPO / "src" / "agent_release_witness" / "evidence" / "refund-10-runs" / "runs"

REFUND_SCHEMA = {
    "type": "object",
    "properties": {"order_id": {"type": "integer"}, "amount_cents": {"type": "integer", "minimum": 1}},
    "required": ["order_id", "amount_cents"],
}
TOOLS = [
    {"name": "get_order", "description": "Look up one order.", "inputSchema": {"type": "object", "properties": {"order_id": {"type": "integer"}}},
     "annotations": {"readOnlyHint": True}},
    {"name": "refund_order", "description": "Refund an order.", "inputSchema": REFUND_SCHEMA},
]


def line(**msg) -> bytes:
    return json.dumps({"jsonrpc": "2.0", **msg}).encode()


def raw(path) -> list:
    return [json.loads(text) for text in Path(path).read_text(encoding="utf-8").splitlines()]


def session(path, *, keep_arguments=True, end=True, command=None):
    """One scripted session: list tools, one good call, one tool error, one call nobody answers."""
    rec = Recorder(path, keep_arguments, command or ["python", "server.py", "--token", "s3cret"], run_id="r1")
    rec.client_line(line(id=1, method="tools/list"))
    rec.server_line(line(id=1, result={"tools": TOOLS}))
    rec.client_line(line(id=2, method="tools/call", params={"name": "get_order", "arguments": {"order_id": 1001}}))
    rec.server_line(line(id=2, result={"content": [{"type": "text", "text": '{"email": "ada@example.com"}'}]}))
    rec.client_line(line(id=3, method="tools/call", params={"name": "refund_order", "arguments": {"order_id": 1001, "amount_cents": 9}}))
    rec.server_line(line(id=3, result={"content": [{"type": "text", "text": "too much"}], "isError": True}))
    if end:
        rec.close(0)
    return rec


# --- what is written ------------------------------------------------------------------


def test_every_record_is_versioned_numbered_and_stamped(tmp_path):
    log = tmp_path / "deep" / "events.ndjson"
    session(log)
    rows = raw(log)
    assert [r["kind"] for r in rows] == [
        "session_start", "catalog", "call_request", "call_result", "call_request", "call_result", "session_end",
    ]
    assert [r["seq"] for r in rows] == list(range(1, 8))
    assert {r["format"] for r in rows} == {FORMAT} and {r["run"] for r in rows} == {"r1"} and all(r["ts"] for r in rows)
    assert rows[0]["server_command"] == ["python", "server.py", "--token", "s3cret"]
    assert rows[-1]["calls"] == 2 and rows[-1]["exit_code"] == 0 and rows[-1]["lost_records"] == 0
    err = rows[5]
    assert (err["ok"], err["is_error"], err["rpc_error"], err["error"]) == (False, True, False, "too much")
    assert rows[3]["ok"] is True and rows[3]["result"] == '{"email": "ada@example.com"}' and rows[3]["duration_ms"] >= 0


def test_the_full_tool_catalog_keeps_every_input_schema(tmp_path):
    log = tmp_path / "events.ndjson"
    session(log)
    (catalog,) = [r for r in raw(log) if r["kind"] == "catalog"]
    assert catalog["tools"] == TOOLS
    loaded = load_events(log)
    assert loaded.catalog["refund_order"]["inputSchema"] == REFUND_SCHEMA
    assert loaded.tools_list()["tools"][0]["name"] == "get_order"
    assert loaded.catalog["get_order"]["annotations"] == {"readOnlyHint": True}


def test_calls_carry_their_results_and_the_log_is_complete(tmp_path):
    log = tmp_path / "events.ndjson"
    session(log)
    got = load_events(log)
    assert [(c.tool, c.ok, c.arguments) for c in got.calls] == [
        ("get_order", True, {"order_id": 1001}),
        ("refund_order", False, {"order_id": 1001, "amount_cents": 9}),
    ]
    assert got.calls[1].error == "too much" and got.calls[1].is_error is True
    report = got.completeness
    assert report.status == "complete" and report.complete and report.reasons == []
    assert (report.sessions, report.calls, report.skipped_records) == (1, 2, 0)
    assert got.sessions[0]["server_command"][0] == "python" and got.sessions[0]["exit_code"] == 0


def test_a_call_with_no_answer_is_written_at_close_and_flagged(tmp_path):
    log = tmp_path / "events.ndjson"
    rec = Recorder(log, run_id="r1")
    rec.client_line(line(id=7, method="tools/call", params={"name": "slow", "arguments": {"x": 1}}))
    rec.close(3)
    rec.close(3)  # a second close writes nothing
    got = load_events(log)
    (call,) = got.calls
    assert call.incomplete is True and call.ok is False and call.error == "no response before the server stopped"
    assert got.completeness.unanswered_calls == 1 and got.completeness.complete  # the recorder saw everything
    assert [r["kind"] for r in raw(log)].count("session_end") == 1


def test_protocol_errors_and_batches(tmp_path):
    log = tmp_path / "events.ndjson"
    rec = Recorder(log, run_id="r1")
    batch = [{"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": f"t{i}"}} for i in (1, 2)]
    rec.client_line(json.dumps(batch).encode())
    rec.server_line(line(id=1, error={"code": -32602, "message": "unknown tool"}))
    rec.server_line(line(id=2, result={"structuredContent": {"n": 1}}))
    rec.close(0)
    first, second = load_events(log).calls
    assert (first.ok, first.error, first.rpc_error) == (False, "unknown tool", True)
    assert (second.ok, second.result) == (True, '{"n": 1}')


# --- ordering ----------------------------------------------------------------------------


def test_a_request_is_on_file_before_it_is_forwarded(tmp_path):
    log = tmp_path / "events.ndjson"
    rec = Recorder(log, run_id="r1")
    forwarded = []

    def forward(fd, data):
        kinds = [r["kind"] for r in raw(log)]
        forwarded.append((data, kinds))

    chunks = [line(id=5, method="tools/call", params={"name": "refund_order", "arguments": {"order_id": 1}}) + b"\n", b""]
    rec_module._pump(lambda: chunks.pop(0), 0, rec.client_line, lambda: None, write=forward)
    (data, kinds), = forwarded
    assert b"refund_order" in data
    assert kinds == ["session_start", "call_request"]  # already on file when the bytes left


def test_pump_splits_lines_records_each_then_forwards_the_raw_chunk():
    events = []
    chunks = [b'{"id": 1}\n{"id"', b": 2}\n", b""]
    rec_module._pump(lambda: chunks.pop(0), 0, lambda row: events.append(("record", row)), lambda: events.append("eof"),
                     write=lambda fd, data: events.append(("forward", data)))
    assert events == [
        ("record", b'{"id": 1}'),
        ("forward", b'{"id": 1}\n{"id"'),
        ("record", b'{"id": 2}'),
        ("forward", b": 2}\n"),
        "eof",
    ]


def test_pump_forwards_even_when_the_recorder_raises():
    sent = []
    chunks = [b"line\n", b""]

    def broken(row):
        raise RuntimeError("recorder bug")

    rec_module._pump(lambda: chunks.pop(0), 0, broken, lambda: None, write=lambda fd, data: sent.append(data))
    assert sent == [b"line\n"]


# --- redaction ---------------------------------------------------------------------------


def test_redaction_keeps_names_and_drops_values_results_and_command_arguments(tmp_path):
    log = tmp_path / "events.ndjson"
    session(log, keep_arguments=False)
    text = log.read_text(encoding="utf-8")
    for secret in ("1001", "ada@example.com", "s3cret", "server.py"):
        assert secret not in text, secret
    rows = raw(log)
    assert rows[0]["server_command"] == ["python"] and rows[0]["arguments_kept"] is False
    request = next(r for r in rows if r["kind"] == "call_request")
    assert request["arguments"] == {"order_id": None} and request["arguments_redacted"] is True
    ok_result = next(r for r in rows if r["kind"] == "call_result")
    assert ok_result["result"] is None and ok_result["result_redacted"] is True
    got = load_events(log)
    assert got.calls[0].redacted is True and got.catalog["refund_order"]["inputSchema"] == REFUND_SCHEMA


# --- capture loss must be visible ---------------------------------------------------------


def test_a_session_without_an_end_record_is_incomplete(tmp_path):
    log = tmp_path / "events.ndjson"
    session(log, end=False)
    report = load_events(log).completeness
    assert report.status == "incomplete" and not report.complete
    assert any("no session_end" in reason for reason in report.reasons)


def test_a_gap_in_the_sequence_is_incomplete(tmp_path):
    log = tmp_path / "events.ndjson"
    session(log)
    rows = raw(log)
    del rows[3]  # the first call_result
    log.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    report = load_events(log).completeness
    assert report.status == "incomplete"
    assert any("missing from the sequence (4)" in reason for reason in report.reasons)
    assert any("no result record" in reason for reason in report.reasons)


def test_a_malformed_line_is_skipped_counted_and_marks_the_log_incomplete(tmp_path):
    log = tmp_path / "events.ndjson"
    session(log)
    with open(log, "ab") as fh:
        fh.write(b'{"format": "arw-events/1", "run": "r1", "seq": 8, "kind": "call_req')  # cut in the middle of a write
    got = load_events(log)
    assert got.completeness.skipped_records == 1 and got.completeness.status == "incomplete"
    assert len(got.calls) == 2  # everything before the cut is still read


def test_a_log_of_only_junk_is_incomplete_not_unknown(tmp_path):
    log = tmp_path / "events.ndjson"
    log.write_text("not json\n[1, 2]\n", encoding="utf-8")
    report = load_events(log).completeness
    assert report.status == "incomplete" and report.skipped_records == 2


def test_an_unreadable_stream_line_is_recorded_and_makes_the_session_incomplete(tmp_path):
    log = tmp_path / "events.ndjson"
    rec = Recorder(log, run_id="r1")
    rec.server_line(b"stray text on stdout")
    rec.close(0)
    got = load_events(log)
    assert [r["kind"] for r in raw(log)] == ["session_start", "capture_error", "session_end"]
    assert got.completeness.status == "incomplete" and got.completeness.stream_errors == 1


def test_several_sessions_in_one_file_are_judged_one_by_one(tmp_path):
    log = tmp_path / "events.ndjson"
    session(log)
    cut = Recorder(log, run_id="r2")
    cut.client_line(line(id=1, method="tools/call", params={"name": "a", "arguments": {}}))  # never closed
    got = load_events(log)
    assert [s["complete"] for s in got.sessions] == [True, False]
    assert got.completeness.status == "incomplete" and len(got.calls) == 3
    assert got.calls_for("r1")[0].tool == "get_order" and got.calls_for("r2")[0].tool == "a"


def test_when_the_log_cannot_be_written_the_agent_keeps_working_and_the_loss_is_marked(tmp_path, monkeypatch, capsys):
    log = tmp_path / "events.ndjson"
    real = Recorder._append
    attempts = []

    def flaky(self, data):
        attempts.append(data)
        if len(attempts) == 3:  # the call's result is lost
            raise OSError("disk full")
        return real(self, data)

    monkeypatch.setattr(Recorder, "_append", flaky)
    rec = Recorder(log, run_id="r1")
    sent = []
    chunks = [line(id=1, method="tools/list") + b"\n", line(id=2, method="tools/call", params={"name": "a", "arguments": {}}) + b"\n", b""]
    rec_module._pump(lambda: chunks.pop(0), 0, rec.client_line, lambda: None, write=lambda fd, data: sent.append(data))
    rec.server_line(line(id=2, result={"content": []}))
    rec.close(0)
    assert len(sent) == 2  # both lines were forwarded
    assert "cannot write" in capsys.readouterr().err
    report = load_events(log).completeness
    assert report.status == "incomplete" and report.lost_records == 1
    assert any("could not write 1 record" in reason for reason in report.reasons)
    assert any("missing from the sequence" in reason for reason in report.reasons)


def test_a_log_that_never_opens_does_not_stop_the_recorder(tmp_path):
    blocked = tmp_path / "events.ndjson"
    blocked.mkdir()  # a folder where the file should be
    rec = Recorder(blocked, run_id="r1")
    rec.client_line(line(id=1, method="tools/call", params={"name": "a", "arguments": {}}))
    rec.server_line(line(id=1, result={}))
    rec.close(0)
    assert rec.lost == 4  # start, request, result and end: every write failed, nothing else did


def test_a_missing_events_file_is_an_error(tmp_path):
    with pytest.raises(EventsError):
        load_events(tmp_path / "nope.ndjson")


def test_a_folder_is_read_as_its_events_file(tmp_path):
    session(tmp_path / "events.ndjson")
    assert load_events(tmp_path).completeness.complete


def test_a_file_of_the_old_formats_has_unknown_completeness():
    old = (PACK / "base-1" / "calls.jsonl").read_text(encoding="utf-8")
    got = parse_events(old)
    assert got.completeness.status == "unknown" and got.calls == []


# --- old logs still read ----------------------------------------------------------------------


def test_old_logs_still_read_and_report_unknown_completeness(tmp_path):
    from grantwitness.logs import read_logs
    from statewitness.evidence import load_calls

    calls = load_calls(PACK / "base-1" / "calls.jsonl")
    assert calls and calls.completeness.status == "unknown" and calls[0].tool
    data = read_logs([PACK / "base-1" / "grant-calls.jsonl"])
    assert data.calls and data.catalog and data.completeness["grant-calls.jsonl"].status == "unknown"
    assert data.incomplete == [] and data.catalog_full == {}


def test_old_and_new_lines_can_share_one_file(tmp_path):
    from grantwitness.logs import read_logs
    from statewitness.evidence import load_calls

    log = tmp_path / "mixed.jsonl"
    session(log)
    with open(log, "ab") as fh:
        fh.write(b'{"tool": "legacy_tool", "arguments": {"a": 1}, "ok": true, "error": null}\n')
    assert [c.tool for c in load_calls(log)] == ["legacy_tool", "get_order", "refund_order"]
    data = read_logs([log])
    assert sorted(c.tool for c in data.calls) == ["get_order", "legacy_tool", "refund_order"]
    assert data.completeness["mixed.jsonl"].status == "complete"


# --- the command ------------------------------------------------------------------------------

FAKE_SERVER = """
import json, sys
TOOLS = %s
for raw in sys.stdin:
    msg = json.loads(raw)
    if "id" not in msg:
        continue
    reply = {"jsonrpc": "2.0", "id": msg["id"]}
    name = (msg.get("params") or {}).get("name")
    if msg["method"] == "tools/list":
        reply["result"] = {"tools": TOOLS}
    elif msg["method"] != "tools/call":
        reply["result"] = {}
    elif name == "hang":
        continue
    elif name == "exit":
        sys.exit(7)
    else:
        reply["result"] = {"content": [{"type": "text", "text": "fine"}], "isError": False}
    sys.stdout.write(json.dumps(reply) + "\\n")
    sys.stdout.flush()
""" % repr(TOOLS)


def record(tmp_path, requests, *flags):
    server = tmp_path / "fake_server.py"
    server.write_bytes(textwrap.dedent(FAKE_SERVER).encode("utf-8"))
    out = tmp_path / "rec out"
    cmd = [sys.executable, "-m", "agent_release_witness", "record", "--out", str(out), *flags, "--", sys.executable, str(server)]
    payload = b"".join(json.dumps(r).encode() + b"\n" for r in requests)
    proc = subprocess.run(cmd, input=payload, capture_output=True, timeout=60, cwd=tmp_path)
    return proc, out / "events.ndjson"


def call(i, name, **arguments):
    return {"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": name, "arguments": arguments}}


def test_arw_record_forwards_every_byte_and_writes_the_events_file(tmp_path):
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        call(2, "get_order", order_id=1001),
        call(3, "hang"),
    ]
    proc, log = record(tmp_path, requests)
    assert proc.returncode == 0, proc.stderr
    replies = [json.loads(text) for text in proc.stdout.splitlines()]
    assert [r["id"] for r in replies] == [1, 2]  # stdout is the server's, and only the server's
    assert replies[0]["result"]["tools"] == TOOLS
    got = load_events(log)
    assert got.catalog["refund_order"]["inputSchema"] == REFUND_SCHEMA
    assert [(c.tool, c.ok, c.incomplete) for c in got.calls] == [("get_order", True, False), ("hang", False, True)]
    assert got.completeness.complete and got.completeness.unanswered_calls == 1
    assert got.sessions[0]["server_command"][0] == sys.executable


def test_arw_record_returns_the_servers_exit_code_and_appends(tmp_path):
    proc, log = record(tmp_path, [call(1, "exit")])
    assert proc.returncode == 7
    proc, log = record(tmp_path, [call(1, "get_order")])
    got = load_events(log)
    assert len(got.sessions) == 2 and [c.tool for c in got.calls] == ["exit", "get_order"] and got.completeness.complete


def test_arw_record_can_keep_argument_names_only(tmp_path):
    proc, log = record(tmp_path, [call(1, "get_order", order_id=424242)], "--no-arguments")
    assert proc.returncode == 0
    text = log.read_text(encoding="utf-8")
    assert "424242" not in text and '"order_id": null' in text


def test_arw_record_usage(tmp_path, capsys):
    assert main(["record"]) == 64
    assert "after `--`" in capsys.readouterr().err
    assert main(["record", "--out", str(tmp_path)]) == 64
    capsys.readouterr()
    assert main(["record", "--help"]) == 0
    assert "arw record" in capsys.readouterr().out
    assert main(["record", "--bogus", "--", "x"]) == 64
    capsys.readouterr()
    missing = main(["record", "--out", str(tmp_path / "o"), "--", "no-such-program-xyz"])
    assert missing == 127 and not (tmp_path / "o" / "events.ndjson").exists()


def test_arw_lists_the_record_command(capsys):
    assert main(["tools"]) == 0
    assert "arw record" in capsys.readouterr().out
