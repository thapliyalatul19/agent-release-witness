# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""A source log that is known to be incomplete keeps an audit from claiming full coverage."""
import json

from agent_release_witness.recorder import Recorder
from grantwitness import audit, read_logs
from grantwitness.audit import CODES
from grantwitness.cli import main
from grantwitness.policy import build_policy
from grantwitness.report import to_html, to_json, to_markdown, to_text

TOOLS = [
    {"name": "get_order", "inputSchema": {"type": "object"}, "annotations": {"readOnlyHint": True}},
    {"name": "send_email", "inputSchema": {"type": "object"}},
]


def line(**msg) -> bytes:
    return json.dumps({"jsonrpc": "2.0", **msg}).encode()


def record(path, end=True):
    rec = Recorder(path, run_id="r1")
    rec.client_line(line(id=1, method="tools/list"))
    rec.server_line(line(id=1, result={"tools": TOOLS}))
    rec.client_line(line(id=2, method="tools/call", params={"name": "get_order", "arguments": {"order_id": 7}}))
    rec.server_line(line(id=2, result={"content": []}))
    if end:
        rec.close(0)


def run(path, **kwargs):
    data = read_logs([path])
    return audit(
        data.catalog, data.calls, logs=1, incomplete={s: data.completeness[s].reasons for s in data.incomplete}, **kwargs
    )


def test_a_whole_log_is_judged_as_before(tmp_path):
    record(tmp_path / "events.ndjson")
    report = run(tmp_path / "events.ndjson")
    assert not report.by_code("CAPTURE_INCOMPLETE") and report.incomplete == {}


def test_a_cut_log_makes_the_result_inconclusive_not_a_pass(tmp_path):
    # Everything granted was used or accepted: without the capture loss this would PASS.
    record(tmp_path / "events.ndjson", end=False)
    policy = build_policy({"grant": ["get_order"]})
    data = read_logs([tmp_path / "events.ndjson"])
    clean = audit(data.catalog, data.calls, policy, logs=1)
    assert clean.verdict == "PASS"
    report = audit(data.catalog, data.calls, policy, logs=1, incomplete={"events.ndjson": data.completeness["events.ndjson"].reasons})
    assert report.verdict == "INCONCLUSIVE" and report.exit_code == 2
    (finding,) = report.by_code("CAPTURE_INCOMPLETE")
    assert finding.tool == "events.ndjson" and finding.severity == "medium" and not finding.gates
    assert any("session_end" in line or "end" in line for line in finding.detail)
    assert "incomplete" in report.headline


def test_a_real_violation_still_fails(tmp_path):
    record(tmp_path / "events.ndjson", end=False)
    policy = build_policy({"grant": ["send_email"]})
    data = read_logs([tmp_path / "events.ndjson"])
    report = audit(data.catalog, data.calls, policy, logs=1, incomplete={"events.ndjson": ["cut"]})
    assert report.verdict == "FAIL" and report.exit_code == 1
    assert "incomplete" in report.headline
    assert report.by_code("CAPTURE_INCOMPLETE")


def test_an_unused_finding_from_an_incomplete_log_says_it_may_be_wrong(tmp_path):
    record(tmp_path / "events.ndjson", end=False)
    report = run(tmp_path / "events.ndjson")
    (unused,) = [f for f in report.findings if f.code == "UNUSED_GRANT"]
    assert any("incomplete" in d for d in unused.detail)


def test_an_older_format_log_does_not_change_the_verdict(tmp_path):
    old = tmp_path / "old.jsonl"
    old.write_text(json.dumps({"tool": "get_order", "arguments": {}, "ok": True}) + "\n", encoding="utf-8")
    data = read_logs([old])
    assert data.completeness["old.jsonl"].status == "unknown" and data.incomplete == []
    policy = build_policy({"grant": ["get_order"]})
    assert audit(None, data.calls, policy, logs=1, incomplete={}).verdict == "PASS"


def test_every_report_format_says_so(tmp_path):
    record(tmp_path / "events.ndjson", end=False)
    report = run(tmp_path / "events.ndjson")
    assert "CAPTURE_INCOMPLETE" in to_text(report) and "incomplete" in to_text(report)
    assert "CAPTURE_INCOMPLETE" in to_markdown(report) and "Capture:" in to_markdown(report)
    assert "CAPTURE_INCOMPLETE" in to_html(report) and "Capture:" in to_html(report)
    data = json.loads(to_json(report))
    assert data["incomplete_sources"][0]["source"] == "events.ndjson"
    assert any(f["code"] == "CAPTURE_INCOMPLETE" for f in data["findings"])


def test_the_command_exits_2_for_a_cut_log(tmp_path, capsys):
    record(tmp_path / "events.ndjson", end=False)
    policy = tmp_path / "policy.json"
    policy.write_text(json.dumps({"grant": ["get_order"]}), encoding="utf-8")
    assert main(["audit", str(tmp_path / "events.ndjson"), "--policy", str(policy), "--no-color"]) == 2
    assert "CAPTURE_INCOMPLETE" in capsys.readouterr().out


def test_the_new_code_is_declared():
    assert "CAPTURE_INCOMPLETE" in CODES
