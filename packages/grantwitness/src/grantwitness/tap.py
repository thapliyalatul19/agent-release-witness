# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""A pass-through recorder for MCP servers that speak over stdio.

Put ``grantwitness tap --log calls.jsonl --`` in front of a server command.
The tap starts the real server, forwards every byte in both directions
unchanged, and records what the agent was offered and what it used:

    catalog       each tools/list reply, with the full input schemas
    call_request  each tools/call, written before it is forwarded
    call_result   its reply

The recording is done by the shared recorder in ``agent_release_witness``, and
the log is its versioned ``events.ndjson`` format. ``grantwitness`` reads that
format and the older tap formats. ``--no-arguments`` keeps argument names only.

It never edits, delays or drops a message. A line it cannot parse is still
forwarded.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Optional

from agent_release_witness import recorder as _shared
from agent_release_witness.recorder import Recorder  # noqa: F401  (kept importable here)

ENV_LOG = "GRANTWITNESS_CALL_LOG"
DEFAULT_LOG = "grantwitness-calls.jsonl"
CHUNK = _shared.CHUNK


def resolve_log_path(explicit: Optional[str]) -> Path:
    return Path(explicit or os.environ.get(ENV_LOG) or DEFAULT_LOG)


def _write_all(fd: int, data: bytes) -> None:
    _shared._write_all(fd, data)


def _pump(read: Any, out_fd: int, observe: Any, on_eof: Any) -> None:
    """Hand complete lines to the recorder, then forward the raw bytes."""
    _shared._pump(read, out_fd, observe, on_eof, write=lambda fd, data: _write_all(fd, data))


def run_tap(server_cmd: list, log_path: Path, keep_arguments: bool = True) -> int:
    """Run the server behind the tap. Returns the server's exit code."""
    return _shared.run_recorder(server_cmd, log_path, keep_arguments, "grantwitness tap", pump=_pump)
