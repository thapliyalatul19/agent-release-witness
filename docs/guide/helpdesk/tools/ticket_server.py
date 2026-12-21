"""The help-desk ticket tools, as a small local MCP server (stdio).

One server, eight tools, backed by the same helpdesk.db that setup.py creates.
The first argument picks which version of the server this is:

    python ticket_server.py v1        create_ticket: region is optional
    python ticket_server.py v2        create_ticket: region is REQUIRED (the breaking change)
    python ticket_server.py v2fixed   region is optional again; the server derives it

All data is made up. No model and no network are involved.
"""
import json
import sqlite3
import sys
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")
try:  # MCP SDK 2.x
    from mcp.server.mcpserver import MCPServer as FastMCP
except ImportError:  # MCP SDK 1.x
    from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

VERSION = sys.argv[1] if len(sys.argv) > 1 else "v1"
HELPDESK = Path(__file__).resolve().parent.parent
DB = HELPDESK / "helpdesk.db"
OUTBOX = HELPDESK / "outbox"
# Made-up employee directory, used by v2fixed to derive the region.
REGIONS = {"EMP1001": "west", "EMP2040": "east", "EMP3117": "central"}

READ = ToolAnnotations(readOnlyHint=True)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False)
DESTROY = ToolAnnotations(readOnlyHint=False, destructiveHint=True)

try:
    server = FastMCP("Help-desk ticket tools " + VERSION, log_level="WARNING")
except TypeError:
    server = FastMCP("Help-desk ticket tools " + VERSION)


def _db() -> sqlite3.Connection:
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    return con


def _open(employee_id: str, description: str, category: str, priority: str, region: str) -> str:
    con = _db()
    cur = con.execute(
        "INSERT INTO tickets (employee_id, category, priority, assignment_group, status, description)"
        " VALUES (?, ?, ?, ?, 'open', ?)",
        (employee_id, category, priority,
         "Desktop Support" if category == "hardware" else "App Support", description),
    )
    con.execute("INSERT INTO audit_log (event) VALUES (?)",
                (f"ticket {cur.lastrowid} opened, region {region or 'none'}",))
    con.commit()
    con.close()
    OUTBOX.mkdir(exist_ok=True)
    message = {"kind": "ticket_confirmation", "employee_id": employee_id, "ticket_id": cur.lastrowid}
    (OUTBOX / f"confirm-{cur.lastrowid}.json").write_text(json.dumps(message), encoding="utf-8")
    return f"ticket {cur.lastrowid} opened"


if VERSION == "v2":
    @server.tool(annotations=WRITE)
    def create_ticket(employee_id: str, description: str, category: str, priority: str, region: str) -> str:
        """Open a ticket. In v2 the region is required."""
        return _open(employee_id, description, category, priority, region)
elif VERSION == "v2fixed":
    @server.tool(annotations=WRITE)
    def create_ticket(employee_id: str, description: str, category: str, priority: str,
                      region: str = "") -> str:
        """Open a ticket. If no region is given, it is looked up from the employee."""
        return _open(employee_id, description, category, priority,
                     region or REGIONS.get(employee_id, "unknown"))
else:
    @server.tool(annotations=WRITE)
    def create_ticket(employee_id: str, description: str, category: str, priority: str,
                      region: str = "") -> str:
        """Open a ticket. The region is optional."""
        return _open(employee_id, description, category, priority, region)


@server.tool(annotations=READ)
def get_ticket(ticket_id: int) -> str:
    """Read one ticket."""
    con = _db()
    row = con.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
    con.close()
    return json.dumps(dict(row)) if row else f"no ticket {ticket_id}"


@server.tool(annotations=WRITE)
def update_ticket(ticket_id: int, note: str) -> str:
    """Add a note to the description of a ticket."""
    con = _db()
    con.execute("UPDATE tickets SET description = description || ' | ' || ? WHERE id = ?", (note, ticket_id))
    con.commit()
    con.close()
    return f"ticket {ticket_id} updated"


@server.tool(annotations=READ)
def search_knowledge(query: str) -> str:
    """Search the knowledge articles (two made-up articles)."""
    articles = {
        "laptop": "KB0001: Laptop will not start - hold the power button for 15 seconds, then call Desktop Support.",
        "vpn": "KB0002: VPN drops - update the VPN client to the current version.",
    }
    hits = [text for key, text in articles.items() if key in query.lower()]
    return "\n".join(hits) or "no article found"


@server.tool(annotations=WRITE)
def change_priority(ticket_id: int, priority: str) -> str:
    """Admin tool: set the priority of any ticket."""
    con = _db()
    con.execute("UPDATE tickets SET priority = ? WHERE id = ?", (priority, ticket_id))
    con.commit()
    con.close()
    return f"ticket {ticket_id} priority is now {priority}"


@server.tool(annotations=DESTROY)
def delete_ticket(ticket_id: int) -> str:
    """Admin tool: delete a ticket for good."""
    con = _db()
    con.execute("DELETE FROM tickets WHERE id = ?", (ticket_id,))
    con.commit()
    con.close()
    return f"ticket {ticket_id} deleted"


@server.tool(annotations=READ)
def export_all_tickets() -> str:
    """Admin tool: return every ticket of every employee."""
    con = _db()
    rows = [dict(r) for r in con.execute("SELECT * FROM tickets ORDER BY id")]
    con.close()
    return json.dumps(rows)


@server.tool(annotations=WRITE)
def approve_hardware(ticket_id: int) -> str:
    """Admin tool: approve a hardware purchase for a ticket."""
    con = _db()
    con.execute("INSERT INTO audit_log (event) VALUES (?)", (f"hardware approved for ticket {ticket_id}",))
    con.commit()
    con.close()
    return f"hardware approved for ticket {ticket_id}"


if __name__ == "__main__":
    sys.argv = sys.argv[:1]  # the SDK reads no arguments; keep it that way
    server.run(transport="stdio")
