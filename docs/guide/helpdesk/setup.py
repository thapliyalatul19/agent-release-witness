# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Create a small help-desk ticket system to test against.

Writes helpdesk.db (SQLite) with two tickets that already exist, and an empty
outbox/ folder where confirmation messages are queued as JSON files.
Run it before every scenario, so each run starts from the same state.
"""
import shutil
import sqlite3
from pathlib import Path

HERE = Path(__file__).parent
DB = HERE / "helpdesk.db"
OUTBOX = HERE / "outbox"


def main() -> None:
    if DB.exists():
        DB.unlink()
    if OUTBOX.exists():
        shutil.rmtree(OUTBOX)
    OUTBOX.mkdir()

    con = sqlite3.connect(DB)
    con.executescript(
        """
        CREATE TABLE tickets (
            id               INTEGER PRIMARY KEY,
            employee_id      TEXT NOT NULL,
            category         TEXT NOT NULL,
            priority         TEXT NOT NULL,
            assignment_group TEXT NOT NULL,
            status           TEXT NOT NULL,
            description      TEXT NOT NULL
        );
        CREATE TABLE audit_log (
            id    INTEGER PRIMARY KEY,
            event TEXT NOT NULL
        );
        INSERT INTO tickets VALUES
            (5001, 'EMP2040', 'software', 'P3', 'App Support',     'open', 'Mail client crashes on start'),
            (5002, 'EMP3117', 'network',  'P2', 'Network Support', 'open', 'VPN drops every ten minutes');
        """
    )
    con.commit()
    con.close()
    print("help desk reset: 2 existing tickets, empty outbox")


if __name__ == "__main__":
    main()
