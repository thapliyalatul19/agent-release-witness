# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
import json
import subprocess
import sys
import textwrap

import pytest

from statewitness.evidence import ToolCall, diagnose, load_calls, select
from statewitness.tap import DEFAULT_LOG, ENV_LOG, Recorder, resolve_log_path

VIA = {"tool": "refund", "args": {"order": 1}}
OK = ToolCall("refund", {"order": 1, "amount": 5})
ERR = ToolCall("refund", {"order": 1, "amount": 5}, ok=False, error="gateway down")
OTHER = ToolCall("refund", {"order": 2})


# --- diagnose ----------------------------------------------------------------


@pytest.mark.parametrize(
    "calls, passed, claimed, code",
    [
        ([], False, True, "never_called"),
        ([ToolCall("lookup", {})], False, True, "never_called"),
        ([OTHER], False, True, "wrong_arguments"),
        ([OK], False, True, "tool_ok_state_unchanged"),
        ([ERR], False, True, "tool_error_ignored"),
        ([ERR], False, False, "tool_failed"),
        ([ERR, OK], False, True, "tool_ok_state_unchanged"),
        ([ERR], True, False, "error_after_commit"),
        ([OK, OK], True, True, "duplicate_call"),
    ],
)
def test_diagnose_codes(calls, passed, claimed, code):
    assert diagnose(VIA, calls, passed, claimed)[0] == code


@pytest.mark.parametrize(
    "calls, passed, claimed",
    [([OK], True, True), ([ERR, OK], True, True), ([ERR], True, True), ([OK], True, False)],
)
def test_diagnose_stays_quiet_when_there_is_nothing_to_explain(calls, passed, claimed):
    assert diagnose(VIA, calls, passed, claimed) is None


def test_diagnose_needs_via_and_a_log():
    assert diagnose(None, [OK], False, True) is None
    assert diagnose(VIA, None, False, True) is None


def test_diagnose_without_args_matches_any_call_to_the_tool():
    assert diagnose({"tool": "refund", "args": None}, [OTHER], False, True)[0] == "tool_ok_state_unchanged"


def test_diagnose_sentences_carry_the_details():
    assert "gateway down" in diagnose(VIA, [ERR], False, True)[1]
    assert '"order": 2' in diagnose(VIA, [OTHER], False, True)[1]
    assert "twice" in diagnose(VIA, [ERR], True, False)[1]


def test_select_filters_by_glob_arguments_and_outcome():
    calls = [OK, ERR, OTHER, ToolCall("lookup", {})]
    assert len(select(calls, "refund")) == 3
    assert len(select(calls, "re*")) == 3
    assert len(select(calls, "refund", {"order": 1})) == 2
    assert select(calls, "refund", {"order": 1}, ok=False) == [ERR]
    assert select(calls, "refund", {"amount": {"$gt": 1}}, ok=True) == [OK]


def test_load_calls_skips_junk_and_reports_a_missing_file(tmp_path):
    assert load_calls(tmp_path / "none.jsonl") is None
    log = tmp_path / "calls.jsonl"
    log.write_text(
        '{"tool": "refund", "arguments": {"order": 1}, "ok": false, "error": "x", "duration_ms": 3.5}\n'
        "not json\n\n"
        '{"no_tool": 1}\n'
        '{"tool": "lookup"}\n',
        encoding="utf-8",
    )
    calls = load_calls(log)
    assert [c.tool for c in calls] == ["refund", "lookup"]
    assert calls[0].ok is False and calls[0].error == "x" and calls[1].ok is True and calls[1].arguments == {}
    assert calls[0].label() == "refund(order=1)"


# --- the recorder ------------------------------------------------------------


def line(**msg) -> bytes:
    return json.dumps({"jsonrpc": "2.0", **msg}).encode()


def records(path) -> list:
    """The finished calls in a tap log, one row per call_result, in the order they finished.

    The tap now writes events.ndjson: each call is a request record and a result
    record. This rebuilds the one-row-per-call shape these tests were written for.
    """
    raw = [json.loads(text) for text in path.read_text(encoding="utf-8").splitlines()]
    requests = {(r["run"], r["call_id"]): r for r in raw if r["kind"] == "call_request"}
    rows = []
    for r in raw:
        if r["kind"] != "call_result":
            continue
        q = requests[(r["run"], r["call_id"])]
        row = {"ts": q["ts"], "tool": r["tool"], "arguments": q["arguments"], "duration_ms": r["duration_ms"],
               "ok": r["ok"], "error": r["error"], "result": r["result"]}
        if r.get("incomplete"):
            row["incomplete"] = True
        if q.get("arguments_redacted"):
            row["arguments_redacted"] = True
        rows.append(row)
    return rows


def test_recorder_pairs_requests_with_responses(tmp_path):
    log = tmp_path / "deep" / "calls.jsonl"
    rec = Recorder(log)
    rec.client_line(line(id=1, method="initialize", params={}))
    rec.client_line(line(id=2, method="tools/call", params={"name": "refund", "arguments": {"order": 1}}))
    rec.client_line(line(id="b", method="tools/call", params={"name": "lookup"}))
    rec.client_line(line(method="notifications/initialized"))
    rec.server_line(line(id=1, result={"capabilities": {}}))
    rec.server_line(line(id="b", result={"content": [{"type": "text", "text": "boom"}], "isError": True}))
    rec.server_line(line(id=2, result={"content": [{"type": "text", "text": '{\n "ok": true\n}'}]}))
    rec.server_line(line(id=99, result={}))
    rec.close()
    first, second = records(log)
    assert first["tool"] == "lookup" and first["ok"] is False and first["error"] == "boom" and first["arguments"] == {}
    assert second == {**second, "tool": "refund", "arguments": {"order": 1}, "ok": True, "error": None,
                      "result": '{"ok": true}'}
    assert second["duration_ms"] >= 0 and second["ts"]


def test_recorder_handles_protocol_errors_batches_and_garbage(tmp_path):
    log = tmp_path / "calls.jsonl"
    rec = Recorder(log)
    batch = [
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "a", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "b", "arguments": {}}},
    ]
    rec.client_line(json.dumps(batch).encode())
    rec.client_line(b"\xff\xfe not json at all")
    rec.server_line(b"[1, 2, 3]")
    rec.server_line(line(id=1, error={"code": -32602, "message": "unknown tool"}))
    rec.server_line(line(id=2, result={"structuredContent": {"n": 1}}))
    rec.server_line(line(id=5, method="sampling/createMessage", params={}))
    got = records(log)
    assert got[0]["ok"] is False and got[0]["error"] == "unknown tool"
    assert got[1]["ok"] is True and got[1]["result"] == '{"n": 1}'
    assert len(got) == 2


def test_recorder_close_writes_calls_that_never_got_an_answer(tmp_path):
    log = tmp_path / "calls.jsonl"
    rec = Recorder(log)
    rec.client_line(line(id=7, method="tools/call", params={"name": "slow", "arguments": {"x": 1}}))
    rec.close()
    rec.close()
    (only,) = records(log)
    assert only["tool"] == "slow" and only["incomplete"] is True and only["ok"] is False
    assert load_calls(log)[0].incomplete is True


def test_a_request_is_on_file_before_the_server_can_answer_it(monkeypatch):
    from statewitness import tap as tap_module

    events = []
    chunks = [b'{"id": 1}\n{"id"', b": 2}\n", b""]
    monkeypatch.setattr(tap_module, "_write_all", lambda fd, data: events.append(("forward", data)))
    tap_module._pump(lambda: chunks.pop(0), 0, lambda row: events.append(("record", row)), lambda: events.append("eof"))
    assert events == [
        ("record", b'{"id": 1}'),
        ("forward", b'{"id": 1}\n{"id"'),
        ("record", b'{"id": 2}'),
        ("forward", b": 2}\n"),
        "eof",
    ]


def test_log_path_comes_from_the_flag_then_the_environment(monkeypatch):
    monkeypatch.delenv(ENV_LOG, raising=False)
    assert str(resolve_log_path(None)) == DEFAULT_LOG
    monkeypatch.setenv(ENV_LOG, "from-env.jsonl")
    assert str(resolve_log_path(None)) == "from-env.jsonl"
    assert str(resolve_log_path("flag.jsonl")) == "flag.jsonl"


# --- the tap as a real process -----------------------------------------------

FAKE_SERVER = '''
import json, sys
for raw in sys.stdin:
    msg = json.loads(raw)
    if "id" not in msg:
        continue
    reply = {"jsonrpc": "2.0", "id": msg["id"]}
    name = (msg.get("params") or {}).get("name")
    if msg["method"] != "tools/call":
        reply["result"] = {"echo": msg["method"], "pad": "x" * 70000}
    elif name == "hang":
        continue
    elif name == "fail":
        reply["result"] = {"content": [{"type": "text", "text": "it broke"}], "isError": True}
    elif name == "exit":
        sys.exit(7)
    else:
        reply["result"] = {"content": [{"type": "text", "text": "fine"}], "isError": False}
    sys.stdout.write(json.dumps(reply) + "\\n")
    sys.stdout.flush()
'''


def run_tap(tmp_path, requests, extra_env=None, log_flag=True):
    import os

    server = tmp_path / "fake_server.py"
    server.write_text(textwrap.dedent(FAKE_SERVER), encoding="utf-8")
    log = tmp_path / "calls.jsonl"
    cmd = [sys.executable, "-m", "statewitness", "tap"]
    if log_flag:
        cmd += ["--log", str(log)]
    cmd += ["--", sys.executable, str(server)]
    payload = b"".join(json.dumps(r).encode() + b"\n" for r in requests)
    env = dict(os.environ, **(extra_env or {}))
    proc = subprocess.run(cmd, input=payload, capture_output=True, timeout=60, cwd=tmp_path, env=env)
    return proc, log


def call(i, name, **arguments):
    return {"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": name, "arguments": arguments}}


def test_tap_forwards_every_byte_and_logs_each_tool_call(tmp_path):
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        call(2, "refund", order=1),
        call(3, "fail"),
        call(4, "hang"),
    ]
    proc, log = run_tap(tmp_path, requests)
    assert proc.returncode == 0, proc.stderr
    replies = [json.loads(text) for text in proc.stdout.splitlines()]
    assert [r["id"] for r in replies] == [1, 2, 3]
    assert len(replies[0]["result"]["pad"]) == 70000
    got = records(log)
    assert [(r["tool"], r["ok"]) for r in got] == [("refund", True), ("fail", False), ("hang", False)]
    assert got[0]["arguments"] == {"order": 1} and got[1]["error"] == "it broke" and got[2]["incomplete"] is True


def test_tap_returns_the_servers_exit_code(tmp_path):
    proc, log = run_tap(tmp_path, [call(1, "exit")])
    assert proc.returncode == 7
    assert records(log)[0]["incomplete"] is True


def test_tap_reads_the_log_path_from_the_environment(tmp_path):
    target = tmp_path / "env-named.jsonl"
    proc, _ = run_tap(tmp_path, [call(1, "refund")], extra_env={ENV_LOG: str(target)}, log_flag=False)
    assert proc.returncode == 0 and records(target)[0]["tool"] == "refund"


def test_tap_appends_so_one_run_can_use_several_servers(tmp_path):
    run_tap(tmp_path, [call(1, "refund")])
    _, log = run_tap(tmp_path, [call(1, "lookup")])
    assert [r["tool"] for r in records(log)] == ["refund", "lookup"]


def test_tap_without_a_server_command_is_a_usage_error(tmp_path):
    proc = subprocess.run([sys.executable, "-m", "statewitness", "tap"], capture_output=True, timeout=60)
    assert proc.returncode == 64 and b"after `--`" in proc.stderr
    missing = subprocess.run(
        [sys.executable, "-m", "statewitness", "tap", "--log", str(tmp_path / "c.jsonl"), "--", "no-such-program-xyz"],
        capture_output=True,
        timeout=60,
    )
    assert missing.returncode == 127
