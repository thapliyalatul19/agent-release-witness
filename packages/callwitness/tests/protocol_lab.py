# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Local, side-effect-free provider for independently checking gate predictions."""
import sys

try:  # MCP SDK 2.x
    from mcp.server.mcpserver import MCPServer as FastMCP
except ImportError:  # MCP SDK 1.x
    from mcp.server.fastmcp import FastMCP

server = FastMCP("Incident lookup fixture")
if sys.argv[1] == "breaking":
    @server.tool()
    def lookup_incident(ticket: str, region: str) -> str:
        return f"Found {ticket} in {region}"
else:
    @server.tool()
    def lookup_incident(ticket: str, region: str = "west") -> str:
        return f"Found {ticket} in {region}"

if __name__ == "__main__":
    server.run(transport="stdio")
