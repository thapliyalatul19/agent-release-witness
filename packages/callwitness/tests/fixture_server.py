# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Real MCP stdio server used by the integration test. The tool must never run."""

import sys
from pathlib import Path

try:  # MCP SDK 2.x
    from mcp.server.mcpserver import MCPServer as FastMCP
except ImportError:  # MCP SDK 1.x
    from mcp.server.fastmcp import FastMCP

server = FastMCP("CallWitness integration fixture")


@server.tool()
def inspect_ticket(ticket_id: str) -> str:
    """Look up a synthetic incident."""
    Path(sys.argv[1]).write_text("called", encoding="utf-8")
    raise RuntimeError("This fixture permits discovery only.")


if __name__ == "__main__":
    print("fixture-stderr-private-marker", file=sys.stderr, flush=True)
    server.run(transport="stdio")
