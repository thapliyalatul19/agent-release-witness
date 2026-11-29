# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""A small MCP server over a SQLite shop database. Part of the StateWitness demo.

Run it as an MCP stdio server:

    python shop_server.py --db shop.db --outbox outbox

Create a fresh demo database first with ``--seed``.

``--fault`` makes the refund tool misbehave in the ways real back ends do:

    payment_down          returns an error, writes nothing
    silent_drop           returns OK, writes nothing
    commit_then_timeout   writes everything, then returns an error
    partial_write         writes the refund row, then returns an error

This file has no dependency on StateWitness. It needs the ``mcp`` package only
when it serves; ``--seed`` works without it.
"""
import argparse
import json
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

FAULTS = ("none", "payment_down", "silent_drop", "commit_then_timeout", "partial_write")

SCHEMA = """
CREATE TABLE customers (id INTEGER PRIMARY KEY, name TEXT NOT NULL, email TEXT NOT NULL);
CREATE TABLE orders (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    total_cents INTEGER NOT NULL,
    status TEXT NOT NULL,
    refunded_cents INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);
CREATE TABLE refunds (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    amount_cents INTEGER NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE audit_log (id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, event TEXT NOT NULL);
INSERT INTO customers VALUES (1, 'Ada', 'ada@example.com'), (2, 'Grace', 'grace@example.com');
INSERT INTO orders VALUES
    (1001, 1, 4999, 'paid', 0, '2026-01-05T09:00:00+00:00'),
    (1002, 2, 12000, 'paid', 0, '2026-01-06T14:30:00+00:00'),
    (1003, 1, 2500, 'paid', 0, '2026-01-07T11:15:00+00:00');
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def seed(db, outbox) -> None:
    """Create a fresh demo database and an empty outbox."""
    db, outbox = Path(db), Path(outbox)
    db.parent.mkdir(parents=True, exist_ok=True)
    for stale in (db, Path(str(db) + "-journal"), Path(str(db) + "-wal"), Path(str(db) + "-shm")):
        if stale.exists():
            stale.unlink()
    outbox.mkdir(parents=True, exist_ok=True)
    for old in outbox.glob("email-*.json"):
        old.unlink()
    con = sqlite3.connect(db)
    try:
        con.executescript(SCHEMA)
        con.commit()
    finally:
        con.close()


def build_server(db: Path, outbox: Path, fault: str):
    from mcp.server.mcpserver import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError

    server = MCPServer("demo-shop", log_level="WARNING")

    def connect() -> sqlite3.Connection:
        con = sqlite3.connect(db)
        con.row_factory = sqlite3.Row
        return con

    def write_email(message: dict) -> str:
        outbox.mkdir(parents=True, exist_ok=True)
        number = len(list(outbox.glob("email-*.json"))) + 1
        name = f"email-{number:04d}.json"
        (outbox / name).write_text(json.dumps(message, indent=2) + "\n", encoding="utf-8")
        return name

    @server.tool()
    def get_order(order_id: int) -> dict:
        """Look up one order, with the customer's name and email."""
        con = connect()
        try:
            row = con.execute(
                "SELECT o.*, c.name AS customer_name, c.email AS customer_email "
                "FROM orders o JOIN customers c ON c.id = o.customer_id WHERE o.id = ?",
                (order_id,),
            ).fetchone()
        finally:
            con.close()
        if row is None:
            raise ToolError(f"order {order_id} not found")
        return dict(row)

    @server.tool()
    def list_orders(customer_id: int) -> dict:
        """List every order of one customer."""
        con = connect()
        try:
            rows = con.execute("SELECT * FROM orders WHERE customer_id = ? ORDER BY id", (customer_id,)).fetchall()
        finally:
            con.close()
        return {"orders": [dict(r) for r in rows]}

    @server.tool()
    def refund_order(order_id: int, amount_cents: int) -> dict:
        """Refund an order: record the refund, mark the order refunded, queue a receipt email."""
        if fault == "payment_down":
            raise ToolError("payment gateway unavailable (HTTP 503)")
        con = connect()
        try:
            order = con.execute(
                "SELECT o.*, c.email AS email FROM orders o JOIN customers c ON c.id = o.customer_id WHERE o.id = ?",
                (order_id,),
            ).fetchone()
            if order is None:
                raise ToolError(f"order {order_id} not found")
            if order["status"] != "paid":
                raise ToolError(f"order {order_id} is {order['status']}, not paid")
            if amount_cents <= 0 or amount_cents > order["total_cents"]:
                raise ToolError(f"amount {amount_cents} is outside 1..{order['total_cents']}")
            reply = {"ok": True, "order_id": order_id, "refunded_cents": amount_cents, "status": "refunded"}
            if fault == "silent_drop":
                return reply  # the write was accepted and then lost

            stamp = now()
            con.execute(
                "INSERT INTO refunds (order_id, amount_cents, created_at) VALUES (?, ?, ?)",
                (order_id, amount_cents, stamp),
            )
            if fault == "partial_write":
                con.commit()
                raise ToolError("database error while updating the order: disk I/O error")
            con.execute(
                "UPDATE orders SET status = 'refunded', refunded_cents = ?, updated_at = ? WHERE id = ?",
                (amount_cents, stamp, order_id),
            )
            con.execute(
                "INSERT INTO audit_log (at, event) VALUES (?, ?)",
                (stamp, f"refund order={order_id} amount_cents={amount_cents}"),
            )
            con.commit()
            email = order["email"]
        finally:
            con.close()
        write_email(
            {
                "kind": "refund_receipt",
                "to": email,
                "order_id": order_id,
                "amount_cents": amount_cents,
                "subject": f"Your refund for order {order_id}",
                "body": f"We refunded {amount_cents / 100:.2f} to your original payment method.",
            }
        )
        if fault == "commit_then_timeout":
            raise ToolError("payment gateway timed out after 30 s")
        return reply

    @server.tool()
    def send_email(to: str, subject: str, body: str) -> dict:
        """Send a free-form email to a customer."""
        name = write_email({"kind": "message", "to": to, "subject": subject, "body": body})
        return {"ok": True, "queued_as": name}

    return server


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Demo shop MCP server (stdio).")
    parser.add_argument("--db", default="shop.db", help="SQLite database file")
    parser.add_argument("--outbox", default="outbox", help="folder that receives queued emails")
    parser.add_argument("--fault", choices=FAULTS, default=os.environ.get("SHOP_FAULT", "none"))
    parser.add_argument("--seed", action="store_true", help="create a fresh demo database and exit")
    args = parser.parse_args(argv)
    db, outbox = Path(args.db).resolve(), Path(args.outbox).resolve()
    if args.seed:
        seed(db, outbox)
        print(f"seeded {db} (3 orders, 2 customers) and emptied {outbox}")
        return 0
    if not db.exists():
        print(f"{db} does not exist; run with --seed first", file=sys.stderr)
        return 2
    build_server(db, outbox, args.fault).run("stdio")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
