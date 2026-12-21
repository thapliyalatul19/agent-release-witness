# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Write a SYNTHETIC OpenTelemetry trace file for the help-desk story.

Nothing here is exported from a real system. A real team exports its traces
from its telemetry backend. This script only writes the same JSON shape
(OTLP JSON), so the example needs no model, no network and no telemetry setup.

Usage: python make_trace.py broken|fixed
  broken -> traces-broken.otlp.json : the clean request and the duplicate-ticket request
  fixed  -> traces-fixed.otlp.json  : the same two requests after the repair
"""
import json
import sys
from pathlib import Path

HERE = Path(__file__).parent
BASE = 1_794_895_200 * 1_000_000_000   # a fixed start time, so every run writes the same file
SEC = 1_000_000_000

CLEAN_TRACE = "a1b2c3d4e5f60718293a4b5c6d7e8f90"
DUP_TRACE = "0f1e2d3c4b5a69788796a5b4c3d2e1f0"


def attr(key, value):
    if isinstance(value, int):
        return {"key": key, "value": {"intValue": str(value)}}
    return {"key": key, "value": {"stringValue": value}}


def span(trace, sid, name, start, end, kind, parent=None, attrs=(), events=(), error=False):
    s = {
        "traceId": trace, "spanId": sid, "name": name, "kind": kind,
        "startTimeUnixNano": str(BASE + int(start * SEC)),
        "endTimeUnixNano": str(BASE + int(end * SEC)),
        "attributes": list(attrs),
        "status": {"code": 2 if error else 1},
    }
    if parent:
        s["parentSpanId"] = parent
    if events:
        s["events"] = list(events)
    return s


def tool_attrs(op, attempt):
    return [attr("gen_ai.operation.name", "execute_tool"),
            attr("gen_ai.tool.name", "create_ticket"),
            attr("ticket.operation.id", op),
            attr("ticket.attempt", attempt)]


def persisted(t, ticket_id):
    return {"name": "ticket.persisted", "timeUnixNano": str(BASE + int(t * SEC)),
            "attributes": [attr("ticket.id", ticket_id)]}


def timeout_event(t):
    return {"name": "exception", "timeUnixNano": str(BASE + int(t * SEC)),
            "attributes": [attr("exception.type", "TimeoutError")]}


def clean(agent, store):
    t, op = CLEAN_TRACE, "req-EMP1002-0001"
    agent += [
        span(t, "c100000000000001", "handle request", 0, 6, 1),
        span(t, "c100000000000002", "create_ticket", 1, 5, 3, "c100000000000001", tool_attrs(op, 1)),
    ]
    store += [span(t, "c100000000000003", "save ticket", 2, 4, 2, "c100000000000002",
                   events=[persisted(4, "5005")])]


def duplicate(agent, store, fixed):
    t, op = DUP_TRACE, "req-EMP1001-0001"
    agent += [
        span(t, "d100000000000001", "handle request", 0, 38, 1),
        span(t, "d100000000000002", "create_ticket", 4, 35, 3, "d100000000000001",
             tool_attrs(op, 1), [timeout_event(35)], error=True),
        span(t, "d100000000000004", "create_ticket", 36, 37, 3, "d100000000000001", tool_attrs(op, 2)),
    ]
    store += [
        span(t, "d100000000000003", "save ticket", 5, 6, 2, "d100000000000002",
             events=[persisted(5, "5003")]),
        span(t, "d100000000000005", "return first ticket" if fixed else "save ticket",
             36, 37, 2, "d100000000000004",
             events=[persisted(36, "5003" if fixed else "5004")]),
    ]


def resource(name, spans):
    return {"resource": {"attributes": [attr("service.name", name)]},
            "scopeSpans": [{"scope": {"name": "guide.helpdesk"}, "spans": spans}]}


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "broken"
    agent, store = [], []
    clean(agent, store)
    duplicate(agent, store, fixed=(mode == "fixed"))
    doc = {"resourceSpans": [resource("helpdesk-assistant", agent), resource("ticket-store", store)]}
    out = HERE / f"traces-{mode}.otlp.json"
    out.write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
    print(out.name)


main()
