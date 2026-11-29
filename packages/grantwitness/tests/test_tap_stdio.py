# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
import asyncio
import json
import sys

import pytest

from grantwitness import read_logs
from grantwitness.catalog import make_tool
from grantwitness.stdio import McpError, StdioSession, snapshot
from grantwitness.tap import Recorder, resolve_log_path

from conftest import SHOP, tool


def tap(log, *extra):
    return [sys.executable, "-m", "grantwitness", "tap", "--log", str(log), *extra, "--"] + SHOP


def line(**message):
    return json.dumps({"jsonrpc": "2.0", **message}).encode()


def records(path) -> list:
    """The finished calls in a tap log, one row per call_result, in the order they finished.

    The tap now writes events.ndjson: each call is a request record and a result
    record. This rebuilds the one-row-per-call shape these tests were written for.
    """
    raw = events(path)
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


def events(path):
    return [json.loads(row) for row in path.read_text(encoding="utf-8").splitlines()]


# --- the recorder, fed by hand -----------------------------------------------


def test_recorder_pairs_calls_and_saves_each_tool_list(tmp_path):
    log = tmp_path / "deep" / "calls.jsonl"
    rec = Recorder(log)
    rec.client_line(line(id=1, method="tools/list"))
    rec.server_line(line(id=1, result={"tools": [dict(tool("a", readOnlyHint=True), description="d"), {"bad": 1}]}))
    rec.client_line(line(id=2, method="tools/call", params={"name": "a", "arguments": {"x": 1}}))
    rec.client_line(line(id="s", method="tools/call", params={"name": "b"}))
    rec.server_line(line(id="s", result={"content": [{"type": "text", "text": "no such order"}], "isError": True}))
    rec.server_line(line(id=2, result={"content": [], "isError": False}))
    rec.client_line(line(id=3, method="tools/call", params={"name": "c", "arguments": {}}))
    rec.server_line(line(id=3, error={"code": -32602, "message": "Unknown tool: c"}))
    rec.client_line(line(id=4, method="tools/call", params={"name": "never_answered", "arguments": {}}))
    rec.server_line(line(method="notifications/progress", params={}))
    rec.server_line(b"not json at all")
    rec.server_line(line(id=99, result={}))
    rec.close()
    rows = records(log)
    (catalog,) = [r for r in events(log) if r["kind"] == "catalog"]
    # the recorder keeps the whole tool, input schema included; the compact view is only a view
    assert catalog["tools"] == [dict(tool("a", readOnlyHint=True), description="d")]
    data = read_logs([log])
    assert data.catalog["a"] == {"name": "a", "description": "d", "annotations": {"readOnlyHint": True}}
    assert data.catalog_full["a"]["inputSchema"] == {"type": "object"}
    assert [(r["tool"], r["ok"], r["error"]) for r in rows] == [
        ("b", False, "no such order"),
        ("a", True, None),
        ("c", False, "Unknown tool: c"),
        ("never_answered", False, "no response before the server stopped"),
    ]
    assert rows[1]["arguments"] == {"x": 1} and rows[3]["incomplete"] is True


def test_recorder_can_keep_argument_names_only(tmp_path):
    log = tmp_path / "calls.jsonl"
    rec = Recorder(log, keep_arguments=False)
    rec.client_line(line(id=1, method="tools/call", params={"name": "pay", "arguments": {"card": "4111", "amount": 5}}))
    rec.server_line(line(id=1, result={"content": []}))
    assert "4111" not in log.read_text(encoding="utf-8")
    row = records(log)[0]
    assert row["arguments"] == {"card": None, "amount": None} and row["arguments_redacted"] is True
    assert read_logs([log]).calls[0].redacted is True


def test_recorder_handles_a_batch_line(tmp_path):
    log = tmp_path / "calls.jsonl"
    rec = Recorder(log)
    batch = [{"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": f"t{i}"}} for i in (1, 2)]
    rec.client_line(json.dumps(batch).encode())
    rec.server_line(json.dumps([{"jsonrpc": "2.0", "id": i, "result": {}} for i in (1, 2)]).encode())
    assert [r["tool"] for r in records(log)] == ["t1", "t2"]


def test_a_request_is_on_file_before_the_server_can_answer_it(monkeypatch):
    from grantwitness import tap as tap_module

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


def test_pump_forwards_even_when_recording_raises(monkeypatch):
    from grantwitness import tap as tap_module

    sent = []
    chunks = [b"line\n", b""]
    monkeypatch.setattr(tap_module, "_write_all", lambda fd, data: sent.append(data))

    def broken(row):
        raise RuntimeError("recorder bug")

    tap_module._pump(lambda: chunks.pop(0), 0, broken, lambda: None)
    assert sent == [b"line\n"]


def test_two_hundred_fast_calls_are_all_paired(tmp_path):
    log = tmp_path / "calls.jsonl"
    with StdioSession(tap(log)) as shop:
        shop.initialize()
        for _ in range(200):
            shop.call_tool("get_order", {"order_id": 1001})
    calls = read_logs([log]).calls
    assert len(calls) == 200 and all(c.ok is True for c in calls)


def test_log_path_order(monkeypatch):
    monkeypatch.delenv("GRANTWITNESS_CALL_LOG", raising=False)
    assert resolve_log_path(None).name == "grantwitness-calls.jsonl"
    monkeypatch.setenv("GRANTWITNESS_CALL_LOG", "from-env.jsonl")
    assert resolve_log_path(None).name == "from-env.jsonl"
    assert resolve_log_path("explicit.jsonl").name == "explicit.jsonl"


# --- the real demo server over stdio -----------------------------------------


def test_snapshot_reads_the_whole_tool_list_and_calls_nothing():
    catalog = snapshot(SHOP)
    names = [t["name"] for t in catalog["tools"]]
    assert names == sorted(names) and len(names) == 6
    risks = {t["name"]: make_tool(t).risk for t in catalog["tools"]}
    assert risks == {
        "delete_customer": "destructive",
        "export_all_orders": "read-only",
        "get_order": "read-only",
        "list_orders": "read-only",
        "refund_order": "write",
        "send_email": "write",
    }
    assert all("inputSchema" in t for t in catalog["tools"])


def test_snapshot_of_a_trimmed_server():
    assert [t["name"] for t in snapshot(SHOP + ["--only", "get_order,refund_order"])["tools"]] == [
        "get_order",
        "refund_order",
    ]


def test_tap_records_what_was_offered_and_what_was_called(tmp_path):
    log = tmp_path / "calls.jsonl"
    with StdioSession(tap(log)) as shop:
        shop.initialize()
        assert len(shop.list_tools()) == 6
        assert shop.call_tool("get_order", {"order_id": 1001})["structuredContent"]["total_cents"] == 4999
        assert shop.call_tool("refund_order", {"order_id": 1001, "amount_cents": 999999})["isError"] is True
        assert shop.call_tool("refund_order", {"order_id": 1001, "amount_cents": 4999})["isError"] is False
        assert shop.call_tool("refund_order", {"order_id": 1001, "amount_cents": 1})["isError"] is True
        with pytest.raises(McpError, match="Unknown tool"):
            shop.call_tool("drop_database", {})
        assert shop.request("ping") == {}
    data = read_logs([log])
    assert len(data.catalog) == 6 and data.catalog["delete_customer"]["annotations"]["destructiveHint"] is True
    assert [(c.tool, c.ok) for c in data.calls] == [
        ("get_order", True),
        ("refund_order", False),
        ("refund_order", True),
        ("refund_order", False),
        ("drop_database", False),
    ]
    assert data.calls[1].error == "amount 999999 is outside 1..4999"
    assert data.calls[4].error == "Unknown tool: drop_database"


def test_tap_appends_across_runs(tmp_path):
    log = tmp_path / "calls.jsonl"
    for order in (1001, 1002):
        with StdioSession(tap(log)) as shop:
            shop.initialize()
            shop.list_tools()
            shop.call_tool("get_order", {"order_id": order})
    data = read_logs([log])
    assert [c.arguments["order_id"] for c in data.calls] == [1001, 1002]


def test_tap_without_argument_values(tmp_path):
    log = tmp_path / "calls.jsonl"
    with StdioSession(tap(log, "--no-arguments")) as shop:
        shop.initialize()
        shop.call_tool("send_email", {"to": "ada@example.com", "subject": "hi", "body": "private words"})
    text = log.read_text(encoding="utf-8")
    assert "ada@example.com" not in text and "private words" not in text and '"to": null' in text


def test_every_demo_tool_works_and_delete_really_deletes():
    with StdioSession(SHOP) as shop:
        shop.initialize()
        assert len(shop.call_tool("export_all_orders", {})["structuredContent"]["orders"]) == 3
        assert len(shop.call_tool("list_orders", {"customer_id": 1})["structuredContent"]["orders"]) == 2
        assert shop.call_tool("delete_customer", {"customer_id": 1})["structuredContent"] == {"ok": True, "deleted_orders": 2}
        assert len(shop.call_tool("export_all_orders", {})["structuredContent"]["orders"]) == 1
        assert shop.call_tool("get_order", {"order_id": 1001})["isError"] is True
        assert shop.call_tool("get_order", {"wrong": 1})["isError"] is True
        assert shop.call_tool("send_email", {"to": "g@example.com", "subject": "s", "body": "b"})["structuredContent"]["queued"] == 1
        with pytest.raises(McpError, match="Method not found"):
            shop.request("resources/list")


def test_client_errors(tmp_path):
    with pytest.raises(McpError, match="cannot start"):
        StdioSession([str(tmp_path / "no-such-program")])
    with pytest.raises(McpError, match="give the server command"):
        StdioSession([])
    silent = [sys.executable, "-c", "import time; time.sleep(30)"]
    session = StdioSession(silent, timeout=0.5)
    with pytest.raises(McpError, match="no reply to initialize within 0.5 s"):
        session.initialize()
    session.proc.kill()
    with pytest.raises(McpError, match="stopped before it answered"):
        snapshot([sys.executable, "-c", "print('hello')"])


def test_client_follows_pages_and_answers_server_requests(tmp_path):
    server = tmp_path / "paged.py"
    server.write_text(
        "import json, sys\n"
        "def send(m):\n"
        "    sys.stdout.write(json.dumps(m) + '\\n'); sys.stdout.flush()\n"
        "print('stray text on stdout', flush=True)\n"
        "for raw in sys.stdin:\n"
        "    m = json.loads(raw)\n"
        "    if 'method' not in m or 'id' not in m:\n"
        "        continue\n"
        "    if m['method'] == 'initialize':\n"
        "        send({'jsonrpc': '2.0', 'id': 'srv-1', 'method': 'ping'})\n"
        "        send({'jsonrpc': '2.0', 'id': 'srv-2', 'method': 'roots/list'})\n"
        "        send({'jsonrpc': '2.0', 'id': m['id'], 'result': {'protocolVersion': '2025-11-25', 'capabilities': {}}})\n"
        "    elif m['method'] == 'tools/list':\n"
        "        cursor = (m.get('params') or {}).get('cursor')\n"
        "        page = {'tools': [{'name': 'second'}]} if cursor == 'p2' else {'tools': [{'name': 'first'}], 'nextCursor': 'p2'}\n"
        "        send({'jsonrpc': '2.0', 'id': m['id'], 'result': page})\n",
        encoding="utf-8",
    )
    assert [t["name"] for t in snapshot([sys.executable, str(server)])["tools"]] == ["first", "second"]


# --- against the official MCP SDK --------------------------------------------

SDK_SERVER = '''
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

server = MCPServer("sdk-server", log_level="WARNING")


@server.tool(annotations=ToolAnnotations(read_only_hint=True))
def read_thing(thing_id: int) -> dict:
    """Read one thing."""
    return {"id": thing_id}


@server.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True))
def drop_thing(thing_id: int) -> dict:
    """Drop one thing."""
    return {"dropped": thing_id}


@server.tool()
def plain_thing() -> dict:
    """No annotations."""
    return {"ok": True}


server.run("stdio")
'''


@pytest.fixture
def sdk_server(tmp_path):
    pytest.importorskip("mcp.server.mcpserver", reason="needs MCP SDK 2.x")
    path = tmp_path / "sdk_server.py"
    path.write_text(SDK_SERVER, encoding="utf-8")
    return [sys.executable, str(path)]


@pytest.mark.requires_mcp
def test_snapshot_of_a_server_built_with_the_official_sdk(sdk_server):
    tools = {t["name"]: t for t in snapshot(sdk_server, timeout=30)["tools"]}
    assert sorted(tools) == ["drop_thing", "plain_thing", "read_thing"]
    assert tools["read_thing"]["annotations"]["readOnlyHint"] is True
    assert tools["drop_thing"]["annotations"]["destructiveHint"] is True
    assert {name: make_tool(raw).risk for name, raw in tools.items()} == {
        "drop_thing": "destructive",
        "plain_thing": "unannotated",
        "read_thing": "read-only",
    }


@pytest.mark.requires_mcp
def test_tap_in_front_of_an_sdk_server(sdk_server, tmp_path):
    log = tmp_path / "calls.jsonl"
    command = [sys.executable, "-m", "grantwitness", "tap", "--log", str(log), "--"] + sdk_server
    with StdioSession(command, timeout=30) as session:
        session.initialize()
        session.list_tools()
        assert session.call_tool("read_thing", {"thing_id": 7})["isError"] is False
    data = read_logs([log])
    assert sorted(data.catalog) == ["drop_thing", "plain_thing", "read_thing"]
    assert [(c.tool, c.ok, c.arguments) for c in data.calls] == [("read_thing", True, {"thing_id": 7})]


@pytest.mark.requires_mcp
def test_the_official_sdk_client_can_use_the_demo_server_through_the_tap(tmp_path):
    mcp = pytest.importorskip("mcp")
    if not hasattr(mcp, "Client"):
        pytest.skip("needs MCP SDK 2.x")
    log = tmp_path / "calls.jsonl"
    command = tap(log)

    async def run():
        params = mcp.StdioServerParameters(command=command[0], args=command[1:])
        async with mcp.Client(params) as shop:
            listed = await shop.list_tools()
            result = await shop.call_tool("get_order", {"order_id": 1002})
            return [t.name for t in listed.tools], result

    names, result = asyncio.run(run())
    assert len(names) == 6 and result.is_error is False
    assert result.structured_content["customer_name"] == "Grace"
    data = read_logs([log])
    assert len(data.catalog) == 6 and [(c.tool, c.ok) for c in data.calls] == [("get_order", True)]
