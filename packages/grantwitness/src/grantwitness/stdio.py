# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""A small MCP client over stdio, enough to read a server's tool list.

It speaks plain JSON-RPC, one message per line, as the MCP stdio transport
defines. It needs no SDK, so ``grantwitness snapshot`` works against a server
built with any SDK version.
"""
from __future__ import annotations

import json
import queue
import subprocess
import threading
import time
from typing import Any, Optional

PROTOCOL = "2025-11-25"


class McpError(RuntimeError):
    """The server did not start, did not answer in time, or returned a protocol error."""


class StdioSession:
    def __init__(self, command: list, timeout: float = 15.0, cwd: Optional[str] = None, env: Optional[dict] = None):
        if not command or not all(isinstance(part, str) for part in command):
            raise McpError("give the server command and its arguments")
        self.timeout = timeout
        self._next = 0
        self._inbox: queue.Queue = queue.Queue()
        try:
            self.proc = subprocess.Popen(
                command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd=cwd, env=env, bufsize=0
            )
        except OSError as exc:
            raise McpError(f"cannot start the server: {exc}") from None
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        try:
            for line in self.proc.stdout:
                if line.strip():
                    self._inbox.put(line)
        except (OSError, ValueError):
            pass
        self._inbox.put(None)

    def _send(self, message: dict) -> None:
        try:
            self.proc.stdin.write(json.dumps(message, ensure_ascii=False).encode("utf-8") + b"\n")
            self.proc.stdin.flush()
        except (OSError, ValueError):
            raise McpError("the server closed its input") from None

    def notify(self, method: str, params: Optional[dict] = None) -> None:
        message: dict = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        self._send(message)

    def request(self, method: str, params: Optional[dict] = None) -> Any:
        self._next += 1
        wanted = self._next
        message: dict = {"jsonrpc": "2.0", "id": wanted, "method": method}
        if params is not None:
            message["params"] = params
        self._send(message)
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                line = self._inbox.get(timeout=max(0.01, deadline - time.monotonic()))
            except queue.Empty:
                raise McpError(f"no reply to {method} within {self.timeout:g} s") from None
            if line is None:
                raise McpError(f"the server stopped before it answered {method}")
            try:
                reply = json.loads(line)
            except ValueError:
                continue  # a server that prints stray text on stdout
            if not isinstance(reply, dict):
                continue
            if "method" in reply:
                if "id" in reply:  # a request from the server; this client offers nothing
                    answer = {"result": {}} if reply["method"] == "ping" else {
                        "error": {"code": -32601, "message": "not supported by this client"}
                    }
                    self._send({"jsonrpc": "2.0", "id": reply["id"], **answer})
                continue
            if reply.get("id") != wanted:
                continue
            if "error" in reply:
                err = reply["error"]
                raise McpError(f"{method} failed: {err.get('message') if isinstance(err, dict) else err}")
            return reply.get("result")

    def initialize(self) -> dict:
        from . import __version__

        result = self.request(
            "initialize",
            {
                "protocolVersion": PROTOCOL,
                "capabilities": {},
                "clientInfo": {"name": "grantwitness", "version": __version__},
            },
        )
        self.notify("notifications/initialized")
        return result if isinstance(result, dict) else {}

    def list_tools(self) -> list:
        tools, cursor, seen = [], None, set()
        while True:
            result = self.request("tools/list", {"cursor": cursor} if cursor else {})
            if not isinstance(result, dict) or not isinstance(result.get("tools"), list):
                raise McpError("tools/list returned no tool list")
            tools.extend(t for t in result["tools"] if isinstance(t, dict))
            cursor = result.get("nextCursor")
            if not cursor:
                return tools
            if cursor in seen:
                raise McpError("the server repeated a tools/list cursor")
            seen.add(cursor)

    def call_tool(self, name: str, arguments: dict) -> dict:
        result = self.request("tools/call", {"name": name, "arguments": arguments})
        return result if isinstance(result, dict) else {}

    def close(self) -> int:
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            return self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            return self.proc.wait()

    def __enter__(self) -> "StdioSession":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()


def snapshot(command: list, timeout: float = 15.0) -> dict:
    """Start the server, read its whole tool list, stop it. No tool is called."""
    with StdioSession(command, timeout=timeout) as session:
        session.initialize()
        tools = session.list_tools()
    return {"tools": sorted(tools, key=lambda t: str(t.get("name")))}
