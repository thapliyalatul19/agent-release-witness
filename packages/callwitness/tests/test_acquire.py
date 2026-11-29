# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
import asyncio
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

import pytest

from callwitness.acquire import AcquisitionError, _discover, capture_stdio, import_calls


def request(name="read_status", arguments=None):
    params = {"name": name, "_meta": {"trace": "private-metadata"}}
    if arguments is not None:
        params["arguments"] = arguments
    return {"jsonrpc": "2.0", "id": "request-7", "method": "tools/call", "params": params}


class ImportTests(unittest.TestCase):
    def test_mixed_message_log_preserves_line_identity_and_discards_metadata(self):
        lines = [
            "",
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            json.dumps({"jsonrpc": "2.0", "id": 7, "result": {"private": "response"}}),
            json.dumps(request(arguments={"ticket": 12})),
            json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "error"}}),
            json.dumps(request()),
        ]
        self.assertEqual(import_calls(lines, "ops"), {
            "version": 1, "calls": [
                {"id": "ops:4", "workflow": "ops", "tool": "read_status", "arguments": {"ticket": 12}},
                {"id": "ops:6", "workflow": "ops", "tool": "read_status", "arguments": {}},
            ],
        })

    def test_malformed_messages_are_rejected_without_echo(self):
        secret = "PRIVATE-MARKER"
        no_id = request()
        del no_id["id"]
        invalid = [
            "{}", "not JSON " + secret, json.dumps(no_id), json.dumps(request(arguments=[secret])),
            json.dumps(request(name=" ")), '{"jsonrpc":"2.0","jsonrpc":"2.0","id":1,"result":null}',
            '{"jsonrpc":"2.0","id":1,"result":1e400}', '{"jsonrpc":"2.0","id":true,"result":0}',
            '{"jsonrpc":"2.0","id":0,"result":null,"error":null}', '{"jsonrpc":"2.0","id":0}',
            '{"jsonrpc":"2.0","id":0,"error":{"code":"3","message":null}}',
        ]
        for item in invalid:
            with self.subTest(item=item), self.assertRaises(AcquisitionError) as ctx:
                import_calls([json.dumps(request()), item], "ops")
            self.assertEqual(str(ctx.exception), "Invalid MCP JSON-RPC message at line 2.")

    def test_empty_workflow_or_no_calls(self):
        with self.assertRaisesRegex(AcquisitionError, "workflow"):
            import_calls([], "  ")
        with self.assertRaisesRegex(AcquisitionError, "no tools/call"):
            import_calls(['{"jsonrpc":"2.0","id":2,"result":{}}'], "ops")


class PaginationTests(unittest.IsolatedAsyncioTestCase):
    def page(self, names, cursor):
        tools = [SimpleNamespace(name=n, inputSchema={"type": "object"}) for n in names]
        return SimpleNamespace(tools=tools, nextCursor=cursor)

    async def test_multiple_pages_preserve_only_input_contracts(self):
        session = AsyncMock()
        session.list_tools.side_effect = [self.page(["z"], ""), self.page(["a"], None)]
        result = await _discover(session)
        self.assertEqual([t["name"] for t in result["tools"]], ["a", "z"])
        self.assertEqual([c.kwargs["cursor"] for c in session.list_tools.await_args_list], [None, ""])
        session.call_tool.assert_not_awaited()

    async def test_repeated_cursor_and_duplicate_names_are_errors(self):
        for pages, error in [
            ([self.page([], "again"), self.page([], "again")], "cursor"),
            ([self.page(["z"], "again"), self.page(["z"], None)], "duplicate"),
        ]:
            with self.subTest(error=error):
                session = AsyncMock()
                session.list_tools.side_effect = pages
                with self.assertRaisesRegex(AcquisitionError, error):
                    await _discover(session)

    async def test_invalid_invocation_fails_before_process_start(self):
        for command, seconds in [([], 1), ([""], 4), (["x"], 0), (["x"], float("nan")), (["x"], float("inf"))]:
            with self.subTest(command=command, seconds=seconds), self.assertRaises(AcquisitionError):
                await capture_stdio(command, seconds)


@pytest.mark.requires_mcp
class LiveCaptureTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_fastmcp_stdio_discovery_does_not_invoke_tool(self):
        fixture = Path(__file__).with_name("fixture_server.py")
        with tempfile.TemporaryDirectory() as temporary:
            marker = Path(temporary, "tool-invoked")
            result = await capture_stdio([sys.executable, str(fixture), str(marker)])
            self.assertFalse(marker.exists())
        self.assertEqual(len(result["tools"]), 1)
        tool = result["tools"][0]
        self.assertEqual(set(tool), {"name", "inputSchema"})
        self.assertEqual(tool["name"], "inspect_ticket")
        self.assertEqual(tool["inputSchema"]["required"], ["ticket_id"])
        self.assertEqual(tool["inputSchema"]["properties"]["ticket_id"]["type"], "string")

    async def test_timeout_returns_even_for_an_unresponsive_server(self):
        command = [sys.executable, "-c", "import time; time.sleep(60)"]
        with self.assertRaisesRegex(AcquisitionError, "Timed out"):
            await asyncio.wait_for(capture_stdio(command, timeout=0.15), 10)

    async def test_missing_server_is_a_clean_input_error(self):
        with self.assertRaisesRegex(AcquisitionError, "executable|start"):
            await capture_stdio(["callwitness-no-such-server-450a6e"], 2)
