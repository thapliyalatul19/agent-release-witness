# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""One live recording, three checks.

The demo shop MCP server runs behind ``arw record`` and a scripted client (no
model) refunds order 1001. The run happens twice: once normally and once with a
fault that answers OK and writes nothing. The database is read straight with
sqlite3, independent of the tool. Then the state check, the schema-change check
and the unused-tool check all read the ONE events.ndjson, and their verdicts
must agree with the direct read.
"""
import copy
import json
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

# The demo shop server needs the MCP SDK 2.x (pip install agent-release-witness[live]).
pytestmark = pytest.mark.requires_mcp

from callwitness.acquire import catalog_from_events, import_calls
from callwitness.engine import analyze
from grantwitness.audit import audit
from grantwitness.logs import read_logs
from grantwitness.stdio import StdioSession
from jsonschema import Draft202012Validator
from statewitness.probes import take_snapshot
from statewitness.runner import judge
from statewitness.spec import load_spec
from statewitness.verdict import Verdict

from agent_release_witness.events import load_events

REPO = Path(__file__).resolve().parent.parent
DEMO = REPO / "packages" / "statewitness" / "src" / "statewitness" / "demo"
SHOP = DEMO / "shop_server.py"

REFUND = {"order_id": 1001, "amount_cents": 4999}


def run_session(root: Path, fault: str):
    """Seed a shop, record a scripted refund through ``arw record``, return the events file."""
    root.mkdir(parents=True)
    db, outbox = root / "shop.db", root / "outbox"
    subprocess.run([sys.executable, str(SHOP), "--seed", "--db", str(db), "--outbox", str(outbox)],
                   check=True, capture_output=True, timeout=60)
    shutil.copy(DEMO / "refund.yaml", root / "refund.yaml")
    spec = load_spec(root / "refund.yaml")
    before = take_snapshot(spec)
    command = [sys.executable, "-m", "agent_release_witness", "record", "--out", str(root / "rec"), "--",
               sys.executable, str(SHOP), "--db", str(db), "--outbox", str(outbox), "--fault", fault]
    with StdioSession(command, timeout=30) as shop:
        shop.initialize()
        assert len(shop.list_tools()) == 4
        assert shop.call_tool("get_order", {"order_id": 1001})["isError"] is False
        reply = shop.call_tool("refund_order", dict(REFUND))
        assert reply["isError"] is False  # both runs answer OK: that is the point of the silent fault
    return spec, before, db, outbox, root / "rec" / "events.ndjson"


def direct_read(db: Path, outbox: Path) -> dict:
    """What actually happened, read from the database file, not from the tool."""
    con = sqlite3.connect(db)
    try:
        status, refunded = con.execute("SELECT status, refunded_cents FROM orders WHERE id = 1001").fetchone()
        refunds = con.execute("SELECT COUNT(*) FROM refunds WHERE order_id = 1001").fetchone()[0]
    finally:
        con.close()
    return {"status": status, "refunded_cents": refunded, "refund_rows": refunds, "emails": len(list(outbox.glob("email-*.json")))}


@pytest.fixture(scope="module")
def runs(tmp_path_factory):
    base = tmp_path_factory.mktemp("e2e")
    return {fault: run_session(base / fault, fault) for fault in ("none", "silent_drop")}


def test_the_database_shows_the_refund_only_in_the_normal_run(runs):
    _, _, db, outbox, _ = runs["none"]
    assert direct_read(db, outbox) == {"status": "refunded", "refunded_cents": 4999, "refund_rows": 1, "emails": 1}
    _, _, db, outbox, _ = runs["silent_drop"]
    assert direct_read(db, outbox) == {"status": "paid", "refunded_cents": 0, "refund_rows": 0, "emails": 0}


def test_one_events_file_holds_the_whole_session(runs):
    for fault in ("none", "silent_drop"):
        events = runs[fault][4]
        got = load_events(events)
        assert got.completeness.status == "complete", got.completeness.reasons
        assert [(c.tool, c.ok) for c in got.calls] == [("get_order", True), ("refund_order", True)]
        assert got.calls[1].arguments == REFUND and got.sessions[0]["exit_code"] is not None
        assert sorted(got.catalog) == ["get_order", "list_orders", "refund_order", "send_email"]
        assert got.catalog["refund_order"]["inputSchema"]["required"] == ["order_id", "amount_cents"]


@pytest.mark.parametrize("fault, verdict, cause", [
    ("none", Verdict.VERIFIED, None),
    ("silent_drop", Verdict.FALSE_SUCCESS, "tool_ok_state_unchanged"),
])
def test_state_check_agrees_with_the_database(runs, fault, verdict, cause):
    spec, before, db, outbox, events = runs[fault]
    result = judge(spec, before, True, "agent reported success", events)
    assert result.verdict is verdict
    assert result.verified == (direct_read(db, outbox)["status"] == "refunded")
    causes = {c.cause_code for c in result.checks if not c.ok} - {None}
    assert causes == ({cause} if cause else set())
    assert bool(result.failed_checks) == (cause is not None)
    assert not result.warnings


def test_schema_change_check_reads_the_same_file(runs):
    events = runs["none"][4]
    lines = events.read_text(encoding="utf-8").splitlines()
    baseline = catalog_from_events(lines)
    candidate = copy.deepcopy(baseline)
    refund = next(t for t in candidate["tools"] if t["name"] == "refund_order")
    refund["inputSchema"]["properties"]["amount_cents"] = {"type": "string"}  # the upgrade: cents become text
    corpus = import_calls(lines, "refund")
    assert corpus["capture"]["status"] == "complete"
    report = analyze(baseline, candidate, corpus)
    by_tool = {c["tool"]: c["status"] for c in report["calls"]}
    assert by_tool == {"get_order": "retained", "refund_order": "regression"}
    # direct read: the scripted client's own arguments against the candidate schema
    assert Draft202012Validator(refund["inputSchema"]).is_valid(REFUND) is False
    assert Draft202012Validator(refund["inputSchema"]).is_valid({"order_id": 1001, "amount_cents": "4999"}) is True


def test_unused_tool_check_reads_the_same_file(runs):
    events = runs["none"][4]
    data = read_logs([events])
    report = audit(data.catalog, data.calls)
    unused = sorted(f.tool for f in report.by_code("UNUSED_GRANT"))
    scripted = {"get_order", "refund_order"}  # what the client called
    _, _, db, outbox, _ = runs["none"]
    with StdioSession([sys.executable, str(SHOP), "--db", str(db), "--outbox", str(outbox)], timeout=30) as shop:
        shop.initialize()
        offered = {t["name"] for t in shop.list_tools()}  # asked of the server directly, not through the recorder
    assert unused == sorted(offered - scripted) == ["list_orders", "send_email"]
    assert data.completeness[events.name].status == "complete" and data.catalog_full["refund_order"]["inputSchema"]
