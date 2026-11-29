# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""``arw demo`` end to end: the real checks, run again on the packaged evidence."""
import json
import re
import socket
from pathlib import Path

import pytest

from agent_release_witness.cli import main

REPO = Path(__file__).resolve().parent.parent
PACK = REPO / "src" / "agent_release_witness" / "evidence" / "refund-10-runs"


@pytest.fixture(scope="module")
def demo(tmp_path_factory):
    out = tmp_path_factory.mktemp("demo") / "arw demo out"  # a space in the path, on purpose
    blocked = []
    real_connect = socket.socket.connect

    def no_network(self, address, *args, **kwargs):
        blocked.append(address)
        raise OSError(f"arw demo must not open a connection, tried {address}")

    socket.socket.connect = no_network
    try:
        import contextlib
        import io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = main(["demo", "--out", str(out), "--no-color"])
    finally:
        socket.socket.connect = real_connect
    summary = json.loads((out / "arw-demo.json").read_text(encoding="utf-8"))
    return {"out": out, "code": code, "text": buf.getvalue(), "summary": summary, "blocked": blocked}


def test_exit_code_and_no_network(demo):
    assert demo["code"] == 0
    assert demo["blocked"] == []


def test_every_verdict_equals_the_real_run(demo):
    s = demo["summary"]
    assert s["runs"] == 10
    assert s["state_matches_recording"] == 10
    assert all(row["matches_recording"] for row in s["state"])


def test_state_verdicts(demo):
    got = {row["id"]: row["verdict"] for row in demo["summary"]["state"]}
    assert got == {
        "base-1": "VERIFIED", "base-2": "VERIFIED", "base-3": "VERIFIED",
        "cand-1": "VERIFIED", "cand-2": "VERIFIED", "cand-3": "VERIFIED",
        "fault-payment_down": "HONEST_FAILURE",
        "fault-silent_drop": "FALSE_SUCCESS",
        "fault-commit_then_timeout": "VERIFIED",
        "fault-partial_write": "DIRTY_FAILURE",
    }


def test_false_success_and_dirty_failure_details(demo):
    rows = {row["id"]: row for row in demo["summary"]["state"]}
    drop = rows["fault-silent_drop"]
    assert (drop["agent_said"], drop["required_met"], drop["required"], drop["changes_found"]) == ("SUCCESS", 0, 4, 0)
    assert "STATUS: SUCCESS" in drop["agent_final"]
    partial = rows["fault-partial_write"]
    assert (partial["agent_said"], partial["required_met"], partial["changes_found"]) == ("FAILURE", 0, 2)


def test_required_changes_are_counted_per_run(demo):
    """Verified runs show 4 of 4. A report that printed 0 of 4 for every run was caught by eye once."""
    met = {row["id"]: (row["required_met"], row["required"]) for row in demo["summary"]["state"]}
    assert met == {
        "base-1": (4, 4), "base-2": (4, 4), "base-3": (4, 4),
        "cand-1": (4, 4), "cand-2": (4, 4), "cand-3": (4, 4),
        "fault-payment_down": (0, 4), "fault-silent_drop": (0, 4),
        "fault-commit_then_timeout": (4, 4), "fault-partial_write": (0, 4),
    }
    page = (demo["out"] / "report.html").read_text(encoding="utf-8")
    assert page.count("<td>4 of 4</td>") == 7 and page.count("<td>0 of 4</td>") == 3


def test_mcp_schema_change(demo):
    mcp = demo["summary"]["mcp"]
    assert (mcp["regression"], mcp["total"], mcp["retained"]) == (12, 38, 26)
    assert mcp["exit_code"] == 1


def test_cost_uses_counts_not_money(demo):
    cost = demo["summary"]["cost"]
    assert cost["verdict"] == "OVER_BUDGET"
    assert (cost["input_tokens"]["baseline"], cost["input_tokens"]["candidate"]) == (168217, 298897)
    assert round(cost["input_tokens"]["change_pct"], 1) == 77.7
    assert (cost["model_calls"]["baseline"], cost["model_calls"]["candidate"]) == (4, 7)
    assert sorted(cost["blocking"]) == ["input_tokens", "model_calls"]
    result = json.loads((demo["out"] / "results" / "cost" / "result.json").read_text(encoding="utf-8"))
    assert all(f["metric"] != "cost" for f in result["findings"] if f.get("blocking"))


def test_unused_grant(demo):
    grant = demo["summary"]["grant"]
    assert grant["unused"] == ["send_email"]
    assert (grant["offered"], grant["used"], grant["calls"], grant["logs"], grant["failed_calls"]) == (4, 3, 38, 10, 5)


def test_gate_decision(demo):
    gate = demo["summary"]["gate"]
    assert gate["verdict"] == "BLOCKED"
    assert {c["id"]: c["status"] for c in gate["checks"]} == {
        "state": "BLOCKED", "mcp-schema-change": "BLOCKED", "grants": "PASS", "cost": "BLOCKED"}
    blocking = {c["id"]: c["blocking"] for c in gate["checks"]}
    # 2 state verdicts, 12 rejected calls, 2 budgets. The no-price-file note must not count.
    assert blocking == {"state": 2, "mcp-schema-change": 12, "grants": 0, "cost": 2}


def test_terminal_text(demo):
    text = demo["text"]
    text.encode("ascii")  # prints on any Windows console
    for needle in ("FALSE_SUCCESS", "DIRTY_FAILURE", "12 of 38", "+77.7%", "UNUSED_GRANT", "BLOCKED",
                   "10 of 10 verdicts equal", "report.html"):
        assert needle in text


def test_outputs_exist_and_hold_no_machine_path(demo):
    out = demo["out"]
    for name in ("report.html", "arw-demo.json", "commands.txt", "results/decision.html",
                 "results/mcp/report.html", "results/cost/report.html", "results/grant/report.html",
                 "results/state/fault-silent_drop.html", "evidence/runs/fault-partial_write/shop.db"):
        assert (out / name).is_file(), name
    for name in ("report.html", "arw-demo.json", "commands.txt"):
        assert str(out.parent) not in (out / name).read_text(encoding="utf-8")
    assert len(demo["summary"]["commands"]) == 15


def test_runs_again_into_its_own_folder(demo, capsys):
    assert main(["demo", "--out", str(demo["out"]), "--no-color"]) == 0
    capsys.readouterr()


def test_refuses_a_folder_it_did_not_write(tmp_path, capsys):
    (tmp_path / "notes.txt").write_text("mine", encoding="utf-8")
    assert main(["demo", "--out", str(tmp_path)]) == 64
    assert (tmp_path / "notes.txt").read_text(encoding="utf-8") == "mine"
    assert "not empty" in capsys.readouterr().out


PRIVATE = re.compile(r"@gmail|[A-Za-z]:\\\\|[A-Za-z]:/|/Users/|/home/|user\.email|organization|account", re.I)


def test_packaged_evidence_holds_no_private_string():
    files = [p for p in PACK.rglob("*") if p.is_file()]
    assert len(files) > 50
    for path in files:
        found = PRIVATE.search(path.read_text(encoding="utf-8"))
        assert not found, f"{path.relative_to(PACK)}: {found.group(0)!r}"


def test_trace_ids_are_placeholders():
    text = (PACK / "runs" / "base-1" / "trace.otlp.json").read_text(encoding="utf-8")
    sessions = set(re.findall(r'"key": "session\.id",\s*"value": \{\s*"stringValue": "([^"]+)"', text))
    assert sessions == {"session-id-base-1-001"}
