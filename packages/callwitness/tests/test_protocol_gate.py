# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Use a real SDK server as an independent oracle for the recorded-call verdict."""
import asyncio
import json
import sys
import unittest
from pathlib import Path

import pytest

from callwitness.acquire import _StdioSession, _start, _stop, capture_stdio, import_calls
from callwitness.engine import analyze


@pytest.mark.requires_mcp
class ProtocolGateTests(unittest.IsolatedAsyncioTestCase):
    async def test_before_and_after_match_actual_fastmcp_acceptance(self):
        calls = [{"ticket": "SYN-42"}, {"ticket": "SYN-43", "region": "east"}]
        trace = [json.dumps({"jsonrpc": "2.0", "id": i, "method": "tools/call",
                             "params": {"name": "lookup_incident", "arguments": args}})
                 for i, args in enumerate(calls, 1)]
        corpus = import_calls(trace, "incident-triage")
        schemas, actual = [], []
        for stage in ("baseline", "breaking"):
            command = [sys.executable, str(Path(__file__).with_name("protocol_lab.py")), stage]
            schemas.append(await capture_stdio(command))
            results = []
            process = await _start(command)
            try:
                session = _StdioSession(process)
                await asyncio.wait_for(session.initialize(), 20)
                for args in calls:
                    reply = await asyncio.wait_for(session.call_tool("lookup_incident", args), 20)
                    results.append(not reply.get("isError"))
            finally:
                await _stop(process)
            actual.append(results)
        self.assertEqual(actual, [[True, True], [False, True]])
        report = analyze(*schemas, corpus)
        for stage, observed in zip(("before", "after"), actual):
            self.assertEqual([not row[stage] for row in report["calls"]], observed)
        self.assertEqual([r["status"] for r in report["calls"]], ["regression", "retained"])
