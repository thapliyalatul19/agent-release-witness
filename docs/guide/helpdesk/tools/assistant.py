# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""A scripted stand-in for the help-desk assistant that talks MCP. No model, no API key.

It plays a fixed list of requests against the ticket tools. The server command
comes after the mode, so a recorder can sit in front of the server:

    python assistant.py full  -- arw record --out rec -- python ticket_server.py v1
    python assistant.py fixed -- arw record --out rec-fixed -- python ticket_server.py v1

Mode "full" is the run the guide records. It makes six calls, among them one
change_priority call and one ticket at priority P1.
Mode "fixed" is the repaired assistant: it needs only four tools and keeps
new tickets at P3 (the P1 case goes to a person instead).
"""
import asyncio
import os
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

EMPLOYEE = "EMP1001"


def script(mode: str):
    yield "Employee: my laptop will not start", "search_knowledge", {"query": "laptop will not start"}
    yield "Employee: open a ticket", "create_ticket", {
        "employee_id": EMPLOYEE, "description": "Laptop will not start",
        "category": "hardware", "priority": "P3"}
    yield "Employee: what is the status?", "get_ticket", {"ticket_id": 5003}
    yield "Employee: add that it is a new laptop", "update_ticket", {
        "ticket_id": 5003, "note": "Laptop is two weeks old"}
    if mode == "full":
        yield "Employee: the whole floor has no mail, open an urgent ticket", "create_ticket", {
            "employee_id": EMPLOYEE, "description": "Mail is down for the whole floor",
            "category": "software", "priority": "P1"}
        yield "Employee: make my laptop ticket urgent too", "change_priority", {
            "ticket_id": 5003, "priority": "P1"}
    else:
        yield "Employee: the whole floor has no mail, open an urgent ticket", "create_ticket", {
            "employee_id": EMPLOYEE, "description": "Mail is down for the whole floor",
            "category": "software", "priority": "P3"}


async def main(mode: str, command: list[str]) -> None:
    params = StdioServerParameters(command=command[0], args=command[1:])
    async with stdio_client(params, errlog=open(os.devnull, "w")) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            await session.list_tools()
            for said, tool, arguments in script(mode):
                result = await session.call_tool(tool, arguments)
                text = result.content[0].text if result.content else ""
                # The MCP SDK renamed this field: isError before 2.0, is_error from 2.0 on.
                failed = getattr(result, "is_error", getattr(result, "isError", False))
                print(f"{said}\n  -> {tool}: {'ERROR ' if failed else ''}{text[:90]}")


if __name__ == "__main__":
    mode, sep, *command = sys.argv[1:]
    assert mode in ("full", "fixed") and sep == "--" and command, __doc__
    asyncio.run(main(mode, command))
