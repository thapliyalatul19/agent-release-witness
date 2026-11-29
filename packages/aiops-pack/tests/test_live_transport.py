# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Exercise the stdio client's normal entry points with an explicit local protocol test peer."""
import subprocess
import sys
import unittest
from contextlib import ExitStack
from unittest.mock import patch

from alertpack.live import _McpSession


PEER = """
import json, sys
for line in sys.stdin:
    request = json.loads(line)
    method = request["method"]
    if method == "notifications/initialized":
        continue
    response = {"jsonrpc": "2.0", "id": request["id"]}
    if method == "initialize":
        response["result"] = {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}}, "serverInfo": {"name": "test-peer"}}
    elif method == "tools/list":
        response["result"] = {"tools": [{"name": "create-silence"}, {"name": "get-silences"}]}
    elif request["params"]["name"] == "invalid-test":
        response["error"] = {"code": -32602, "message": "invalid parameters"}
    else:
        print(json.dumps({"jsonrpc": "2.0", "method": "notifications/message"}), flush=True)
        response["result"] = {"content": [{"type": "text", "text": "[]"}]}
    print(json.dumps(response), flush=True)
"""


class StdioTransportTest(unittest.TestCase):
    def test_handshake_call_error_and_cleanup(self):
        popen = subprocess.Popen

        def start_peer(_ignored, **kwargs):
            return popen([sys.executable, "-u", "-c", PEER], **kwargs)

        with ExitStack() as stack, patch("alertpack.live.subprocess.Popen", side_effect=start_peer):
            session = _McpSession("unused", stack)
            result = session.request("tools/call", {"name": "get-silences", "arguments": {}})
            self.assertEqual(result["content"][0]["text"], "[]")
            with self.assertRaisesRegex(RuntimeError, "invalid parameters"):
                session.request("tools/call", {"name": "invalid-test", "arguments": {}})
        self.assertEqual(session.process.returncode, 0)
