# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Run an in-process ticket client and SQLite service, and export their OTLP spans."""

from __future__ import annotations

import json
import secrets
import sqlite3
import time
from contextlib import closing
from pathlib import Path

MAPPING = {
    "operation_id_attribute": "ticket.request.id",
    "attempt_attribute": "ticket.request.attempt",
    "receipt_service": "ticket-store",
    "receipt_event": "ticket.persisted",
    "receipt_id_attribute": "ticket.row.id",
}


def _attributes(**values):
    attrs = []
    for key, value in values.items():
        tag = "intValue" if isinstance(value, int) else "stringValue"
        attrs.append({"key": key, "value": {tag: str(value)}})
    return attrs


class _Trace:
    def __init__(self):
        self.trace_id = secrets.token_hex(16)
        self.spans = {"triage-agent": [], "ticket-store": []}
        self.wall_start = time.time_ns()
        self.monotonic_start = time.monotonic_ns()

    def now(self):
        return str(self.wall_start + (time.monotonic_ns() - self.monotonic_start))

    def start(self, service, name, kind, parent=None, **attributes):
        span = {
            "traceId": self.trace_id,
            "spanId": secrets.token_hex(8),
            "startTimeUnixNano": self.now(),
            "name": name,
            "kind": kind,
            "attributes": _attributes(**attributes),
        }
        if parent is not None:
            span["parentSpanId"] = parent["spanId"]
        self.spans[service].append(span)
        return span

    def event(self, span, name, **attributes):
        span.setdefault("events", []).append(
            {"name": name, "timeUnixNano": self.now(), "attributes": _attributes(**attributes)}
        )

    def end(self, span, *, error=False):
        span["endTimeUnixNano"] = self.now()
        span["status"] = {"code": 2 if error else 1}

    def export(self, *, client_only=False):
        resources = []
        for service, spans in self.spans.items():
            if client_only and service == "ticket-store":
                continue
            resources.append({
                "resource": {"attributes": _attributes(**{"service.name": service})},
                "scopeSpans": [
                    {"scope": {"name": "example.ticketing"}, "spans": spans}
                ],
            })
        return {"resourceSpans": resources}


def _open_ticket(db, trace, client, operation):
    server = trace.start("ticket-store", "persist ticket", 2, parent=client)
    # Broken mode allows repeated operation keys. Fixed mode has a UNIQUE index.
    # In fixed mode the second insert does nothing, then the query recovers the original.
    with db:
        db.execute(
            "INSERT INTO tickets (operation) VALUES (?) ON CONFLICT DO NOTHING",
            (operation,),
        )
    row_id = db.execute(
        "SELECT id FROM tickets WHERE operation = ? ORDER BY id DESC LIMIT 1",
        (operation,),
    ).fetchone()[0]
    # Evidence comes from a post-commit read. An idempotent lookup can observe the same ID.
    trace.event(server, "ticket.persisted", **{"ticket.row.id": f"TKT-{row_id:04d}"})
    trace.end(server)


def _run(*, idempotent):
    trace = _Trace()
    operation = "network-alarm-041"
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE tickets (id INTEGER PRIMARY KEY, operation TEXT NOT NULL)")
        if idempotent:
            db.execute("CREATE UNIQUE INDEX by_operation ON tickets(operation)")
        root = trace.start("triage-agent", "triage network alarm", 1)
        for attempt in (1, 2):
            client = trace.start(
                "triage-agent", "open ticket", 3, parent=root,
                **{"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": "open_ticket",
                   "ticket.request.id": operation, "ticket.request.attempt": attempt},
            )
            try:
                _open_ticket(db, trace, client, operation)
                if attempt == 1:
                    # A deliberate loss at the in-process transport boundary, after the service returns.
                    raise TimeoutError("simulated lost acknowledgement")
            except TimeoutError:
                trace.event(client, "exception", **{"exception.type": "TimeoutError"})
                trace.end(client, error=True)
                continue
            trace.end(client)
            break
        trace.end(root)
    return trace


def create_demo(directory: Path) -> dict[str, Path]:
    """Create three OTLP exports and a sample mapping. Refuse to overwrite an existing file."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    paths = {name: directory / f"{name}.otlp.json" for name in ("duplicate", "client-only", "fixed")}
    paths["mapping"] = directory / "mapping.json"
    for path in paths.values():
        if path.exists() or path.is_symlink():
            raise FileExistsError(f"demo output already exists: {path}")
    broken = _run(idempotent=False)
    fixed = _run(idempotent=True)
    payloads = {
        "duplicate": broken.export(),
        "client-only": broken.export(client_only=True),
        "fixed": fixed.export(),
        "mapping": MAPPING,
    }
    created = []
    try:
        for name, path in paths.items():
            with path.open("x", encoding="utf-8") as output:
                created.append(path)
                json.dump(payloads[name], output, indent=2, ensure_ascii=False)
                output.write("\n")
    except BaseException:
        for path in reversed(created):
            path.unlink(missing_ok=True)
        raise
    return paths
