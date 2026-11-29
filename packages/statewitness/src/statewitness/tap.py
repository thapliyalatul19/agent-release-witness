# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""A pass-through recorder for MCP servers that speak over stdio.

Put ``statewitness tap --log calls.jsonl --`` in front of a server command.
The tap starts the real server, forwards every byte in both directions
unchanged, and records the tool list and every ``tools/call``.

The recording is done by the shared recorder in ``agent_release_witness``, and
the log is its versioned ``events.ndjson`` format. ``statewitness`` reads that
format and the older one-line-per-call format.

It never edits, delays or drops a message. If a line cannot be parsed it is
still forwarded. It matches requests to responses by JSON-RPC id only, so it
does not depend on the protocol version or on the initialize handshake.
"""
from __future__ import annotations

import os
from pathlib import Path as FsPath
from typing import Any, Optional

from agent_release_witness import recorder as _shared
from agent_release_witness.recorder import Recorder  # noqa: F401  (kept importable here)

ENV_LOG = "STATEWITNESS_CALL_LOG"
DEFAULT_LOG = "statewitness-calls.jsonl"
CHUNK = _shared.CHUNK


def resolve_log_path(explicit: Optional[str]) -> FsPath:
    return FsPath(explicit or os.environ.get(ENV_LOG) or DEFAULT_LOG)


def _write_all(fd: int, data: bytes) -> None:
    _shared._write_all(fd, data)


def _pump(read: Any, out_fd: int, observe: Any, on_eof: Any) -> None:
    """Hand complete lines to the recorder, then forward the raw bytes."""
    _shared._pump(read, out_fd, observe, on_eof, write=lambda fd, data: _write_all(fd, data))


def run_tap(server_cmd: list, log_path: FsPath) -> int:
    """Run the server behind the tap. Returns the server's exit code."""
    return _shared.run_recorder(server_cmd, log_path, True, "statewitness tap", pump=_pump)
