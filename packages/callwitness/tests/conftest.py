# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
import subprocess
import sys

import pytest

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
