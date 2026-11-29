# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Import a raw MCP message log or discover a trusted local server's input contracts."""

from __future__ import annotations

import asyncio
import json
import math
import subprocess
from types import SimpleNamespace
from typing import Iterable

from agent_release_witness.events import assemble, is_event

from .jsonio import loads


class AcquisitionError(ValueError):
    """A user-facing acquisition failure with no raw payload in its message."""


def _rpc_kind(message):
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        raise ValueError
    if "id" in message and type(message["id"]) not in (str, int):
        if not (message["id"] is None and "error" in message and "method" not in message):
            raise ValueError
    if "method" in message:
        if not isinstance(message["method"], str) or not message["method"].strip():
            raise ValueError
        if "result" in message or "error" in message:
            raise ValueError
        if "params" in message and not isinstance(message["params"], (list, dict)):
            raise ValueError
        return message["method"]
    if "id" not in message or ("result" in message) == ("error" in message):
        raise ValueError
    if "error" in message:
        err = message["error"]
        if not isinstance(err, dict) or type(err.get("code")) is not int or not isinstance(err.get("message"), str):
            raise ValueError
    return None


def import_calls(stream: Iterable[str], workflow: str) -> dict:
    """Extract tools/call requests. IDs remain stable across imports of the same file."""
    if not isinstance(workflow, str) or not workflow.strip():
        raise AcquisitionError("A nonempty workflow label is required.")
    calls = []
    events = []
    for number, line in enumerate(stream, 1):
        if not line.strip():
            continue
        try:
            message = loads(line)
            if is_event(message):
                events.append((number, message))
                continue
            if _rpc_kind(message) != "tools/call":
                continue
            params = message.get("params")
            if "id" not in message or not isinstance(params, dict):
                raise ValueError
            tool = params.get("name")
            arguments = params.get("arguments", {})
            if not isinstance(tool, str) or not tool.strip() or not isinstance(arguments, dict):
                raise ValueError
        except (ValueError, RecursionError, TypeError):
            raise AcquisitionError(f"Invalid MCP JSON-RPC message at line {number}.") from None
        calls.append({"id": f"{workflow}:{number}", "workflow": workflow, "tool": tool, "arguments": arguments})
    if events:
        return _import_events(events, calls, workflow)
    if not calls:
        raise AcquisitionError("The log contains no tools/call requests.")
    return {"version": 1, "calls": calls}


def _import_events(events: list, calls: list, workflow: str) -> dict:
    """Corpus from an ``arw record`` log. The corpus says whether the recording was whole."""
    if calls:
        raise AcquisitionError("The log mixes raw JSON-RPC lines with arw record events. Import them separately.")
    log = assemble(events)
    for call in log.calls:
        if not call.request_seen:
            continue
        if call.redacted:
            raise AcquisitionError("The log was recorded without argument values, so its calls cannot be checked against a schema.")
        if not isinstance(call.tool, str) or not call.tool.strip():
            raise AcquisitionError(f"Invalid tools/call record at line {call.line}.")
        calls.append({"id": f"{workflow}:{call.line}", "workflow": workflow, "tool": call.tool,
                      "arguments": call.arguments})
    if not calls:
        raise AcquisitionError("The log contains no tools/call requests.")
    report = log.completeness
    return {"version": 1, "calls": calls, "capture": {"status": report.status, "reasons": list(report.reasons)}}


def catalog_from_events(lines: Iterable[str]) -> dict:
    """The full tool catalog an ``arw record`` log saw, as ``{"tools": [...]}`` for ``check``.

    Each tool keeps its name and complete input schema, the same shape
    ``capture_stdio`` returns.
    """
    pairs = []
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            message = loads(line)
        except (ValueError, RecursionError, TypeError):
            raise AcquisitionError(f"Invalid JSON at line {number}.") from None
        if is_event(message):
            pairs.append((number, message))
    tools = assemble(pairs).catalog
    if not tools:
        raise AcquisitionError("The log holds no tool catalog. Record a session that lists tools.")
    return {"tools": [{"name": name, "inputSchema": tools[name].get("inputSchema")} for name in sorted(tools)]}


PROTOCOL_VERSION = "2025-11-25"
_LINE_LIMIT = 32 * 1024 * 1024
_SHUTDOWN_GRACE = 2.0


class _StdioSession:
    """A minimal MCP client over stdio: plain JSON-RPC, one message per line.

    It needs no SDK, so discovery works against a server built with any SDK
    version or with none. It offers the server no client capabilities.
    """

    def __init__(self, process):
        self._process = process
        self._next = 0

    async def _send(self, message: dict) -> None:
        try:
            self._process.stdin.write(json.dumps(message, ensure_ascii=False).encode("utf-8") + b"\n")
            await self._process.stdin.drain()
        except (OSError, ValueError):
            raise AcquisitionError("The MCP server closed its input.") from None

    async def request(self, method: str, params=None):
        self._next += 1
        wanted = self._next
        message = {"jsonrpc": "2.0", "id": wanted, "method": method}
        if params is not None:
            message["params"] = params
        await self._send(message)
        while True:
            try:
                line = await self._process.stdout.readline()
            except ValueError:
                raise AcquisitionError("The MCP server sent a message that is too large.") from None
            if not line:
                raise AcquisitionError("MCP initialization or tool discovery failed: the server stopped before it answered.")
            text = line.decode("utf-8", errors="replace").strip()
            if not text.startswith("{"):
                continue  # a server that prints stray text on stdout
            try:
                reply = loads(text)
            except (ValueError, RecursionError):
                raise AcquisitionError("The MCP server sent a message that is not acceptable JSON.") from None
            if not isinstance(reply, dict):
                continue
            if "method" in reply:
                if "id" in reply:  # a request from the server; this client offers nothing
                    answer = {"result": {}} if reply["method"] == "ping" else {
                        "error": {"code": -32601, "message": "not supported by this client"}}
                    await self._send({"jsonrpc": "2.0", "id": reply["id"], **answer})
                continue
            if reply.get("id") != wanted:
                continue
            if "error" in reply:
                raise AcquisitionError("MCP initialization or tool discovery failed: the server returned an error.")
            return reply.get("result")

    async def initialize(self) -> None:
        from . import __version__

        await self.request("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "callwitness", "version": __version__},
        })
        await self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    async def list_tools(self, cursor=None):
        result = await self.request("tools/list", {} if cursor is None else {"cursor": cursor})
        if not isinstance(result, dict) or not isinstance(result.get("tools"), list):
            raise AcquisitionError("The server returned no tool list.")
        tools = []
        for tool in result["tools"]:
            if (not isinstance(tool, dict) or not isinstance(tool.get("name"), str)
                    or not isinstance(tool.get("inputSchema"), dict)):
                raise AcquisitionError("The server returned a tool without a name or an input schema.")
            tools.append(SimpleNamespace(name=tool["name"], inputSchema=tool["inputSchema"]))
        cursor = result.get("nextCursor")
        if cursor is not None and not isinstance(cursor, str):
            raise AcquisitionError("The server returned an invalid tools/list pagination cursor.")
        return SimpleNamespace(tools=tools, nextCursor=cursor)

    async def call_tool(self, name: str, arguments: dict) -> dict:
        result = await self.request("tools/call", {"name": name, "arguments": arguments})
        return result if isinstance(result, dict) else {}


async def _start(command: list[str]):
    try:
        return await asyncio.create_subprocess_exec(
            *command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, limit=_LINE_LIMIT)
    except (FileNotFoundError, NotADirectoryError):
        raise AcquisitionError("The MCP server executable could not be found.") from None
    except (OSError, ValueError):
        raise AcquisitionError("Could not start the MCP server.") from None


async def _stop(process) -> None:
    try:
        if process.stdin is not None:
            process.stdin.close()
        await asyncio.wait_for(process.wait(), _SHUTDOWN_GRACE)
    except (asyncio.TimeoutError, OSError, ValueError):
        try:
            process.kill()
        except ProcessLookupError:
            pass
        await process.wait()


async def _discover(session):
    await session.initialize()
    tools = {}
    cursors = set()
    cursor = None
    while True:
        page = await session.list_tools(cursor=cursor)
        for tool in page.tools:
            if not tool.name.strip() or tool.name in tools:
                raise AcquisitionError("The server returned an empty or duplicate tool name.")
            tools[tool.name] = {"name": tool.name, "inputSchema": tool.inputSchema}
        cursor = page.nextCursor
        if cursor is None:
            break
        if cursor in cursors:
            raise AcquisitionError("The server repeated a tools/list pagination cursor.")
        cursors.add(cursor)
    return {"tools": [tools[name] for name in sorted(tools)]}


async def capture_stdio(command: list[str], timeout: float = 15) -> dict:
    """Start an explicit argv, negotiate MCP, and list every tools page.

    No tool is called. The server's stderr is discarded. The deadline covers
    start-up and discovery; the server then gets a short grace period to exit
    before it is killed.
    """
    if not command or not isinstance(command, (tuple, list)) or not all(isinstance(s, str) for s in command):
        raise AcquisitionError("Provide a server executable and its arguments.")
    if not command[0].strip() or any("\x00" in s for s in command):
        raise AcquisitionError("The server command is invalid.")
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not math.isfinite(timeout) or timeout <= 0:
        raise AcquisitionError("The timeout must be a finite positive number of seconds.")
    process = await _start(list(command))
    try:
        return await asyncio.wait_for(_discover(_StdioSession(process)), timeout=timeout)
    except asyncio.TimeoutError:
        raise AcquisitionError("Timed out waiting for MCP discovery.") from None
    finally:
        await _stop(process)
