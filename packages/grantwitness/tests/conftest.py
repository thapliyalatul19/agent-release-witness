# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
import json
import subprocess
import sys
from pathlib import Path

import pytest

from grantwitness import Call

SRC = Path(__file__).resolve().parents[1] / "src" / "grantwitness"
SHOP = [sys.executable, str(SRC / "demo" / "shop_server.py")]


def tool(name, **annotations):
    raw = {"name": name, "inputSchema": {"type": "object"}}
    if annotations:
        raw["annotations"] = annotations
    return raw


def catalog(*tools):
    return {t["name"]: t for t in tools}


def call(name, ok=True, line=1, source="run.jsonl", **arguments):
    return Call(name, arguments, ok, None, "2026-01-01T00:00:00+00:00", source, line)


def jsonl(*records):
    return "\n".join(json.dumps(r) for r in records) + "\n"


@pytest.fixture
def shop_catalog():
    return catalog(
        tool("get_order", readOnlyHint=True),
        tool("refund_order", readOnlyHint=False, destructiveHint=False),
        tool("delete_customer", destructiveHint=True),
        tool("legacy_sync"),
    )


@pytest.fixture
def write(tmp_path):
    def _write(name, content):
        path = tmp_path / name
        if not isinstance(content, str):
            content = json.dumps(content)
        path.write_bytes(content.encode("utf-8"))
        return path

    return _write


# Tests marked ``requires_mcp`` need the MCP SDK to load, in this process and in
# the child servers it starts. A missing package, or a DLL that the system blocks
# (pydantic_core on a locked-down Windows), must skip them rather than fail them.
_MCP_REASON = []


def mcp_block_reason():
    """Why the MCP SDK cannot load here, or "" when it can. Probed once per session."""
    if not _MCP_REASON:
        done = subprocess.run([sys.executable, "-c", "import mcp, pydantic_core"],
                              capture_output=True, text=True, errors="replace")
        lines = done.stderr.strip().splitlines() if done.returncode else []
        _MCP_REASON.append(f"MCP SDK cannot be imported in this Python: {lines[-1] if lines else 'unknown error'}" if done.returncode else "")
    return _MCP_REASON[0]


def pytest_configure(config):
    config.addinivalue_line("markers", "requires_mcp: needs the MCP SDK to load; skipped when it cannot")


def pytest_runtest_setup(item):
    if item.get_closest_marker("requires_mcp"):
        reason = mcp_block_reason()
        if reason:
            pytest.skip(reason)