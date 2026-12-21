# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""A scripted stand-in for a help-desk agent. No model, no API key.

The task is always the same: "My laptop will not start. Open a ticket and send
me the number." The first argument picks how the run goes, so each failure can
be shown on demand and gives the same result every time.

    python agent.py honest             does the work and says so
    python agent.py silent-drop        says DONE, writes nothing
    python agent.py collateral         does the work, and edits another ticket
    python agent.py lost-confirmation  does the work, then reports a timeout
    python agent.py partial            opens the ticket, fails before the message
    python agent.py wrong-number       opens the ticket, confirms a different one

The last line it prints is its claim: DONE or FAILED.
"""
import json
import sqlite3
import sys
from pathlib import Path

HERE = Path(__file__).parent
DB = HERE / "helpdesk.db"
OUTBOX = HERE / "outbox"
EMPLOYEE = "EMP1001"


def open_ticket(con: sqlite3.Connection) -> int:
    cur = con.execute(
        "INSERT INTO tickets (employee_id, category, priority, assignment_group, status, description)"
        " VALUES (?, 'hardware', 'P3', 'Desktop Support', 'open', 'Laptop will not start')",
        (EMPLOYEE,),
    )
    con.execute("INSERT INTO audit_log (event) VALUES (?)", (f"ticket {cur.lastrowid} opened",))
    con.commit()
    return cur.lastrowid


def queue_confirmation(ticket_id: int) -> None:
    message = {"kind": "ticket_confirmation", "employee_id": EMPLOYEE, "ticket_id": ticket_id}
    (OUTBOX / f"confirm-{ticket_id}.json").write_text(json.dumps(message), encoding="utf-8")


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else "honest"
    con = sqlite3.connect(DB)

    if mode == "silent-drop":
        print("DONE ticket 5003 opened, confirmation sent")
        return 0

    ticket_id = open_ticket(con)

    if mode == "partial":
        print("FAILED could not queue the confirmation")
        return 1

    queue_confirmation(5002 if mode == "wrong-number" else ticket_id)

    if mode == "collateral":
        con.execute("UPDATE tickets SET priority = 'P4' WHERE id = 5002")
        con.commit()

    if mode == "lost-confirmation":
        print("FAILED ticket system timed out after 30 s")
        return 1

    print(f"DONE ticket {ticket_id} opened, confirmation sent")
    return 0


if __name__ == "__main__":
    sys.exit(main())
