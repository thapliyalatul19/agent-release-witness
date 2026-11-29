# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Read ``events.ndjson``, the log ``arw record`` writes.

``load_events`` returns the full tool catalog, the calls with their results,
and a completeness report. A session is incomplete when:

* it has no ``session_end`` (the recorder was killed or the file was cut),
* ``seq`` has a gap (a write failed or a line was lost),
* the end record counts lost writes or unreadable stream lines,
* a request has no result, or a result has no request,
* the file holds lines that are not JSON (they are skipped and counted).

A log with no event records at all has status ``unknown``: older tap logs do
not say whether they are whole.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional

from .recorder import EVENTS_NAME, FORMAT

__all__ = ["Completeness", "EventCall", "EventLog", "EventsError", "assemble", "is_event", "load_events", "parse_events"]

KINDS = ("session_start", "catalog", "call_request", "call_result", "capture_error", "session_end")


class EventsError(ValueError):
    """The events file is missing or unreadable."""


@dataclass
class EventCall:
    tool: str
    arguments: dict = field(default_factory=dict)
    ok: Optional[bool] = None
    error: Optional[str] = None
    result: Optional[str] = None
    duration_ms: Optional[float] = None
    ts: str = ""
    run: str = ""
    call_id: str = ""
    seq: int = 0
    line: int = 0  # line number of the request in the file
    ordinal: int = 0  # position among the log's catalog and call records: what older tap logs gave as the line
    is_error: bool = False  # the tool reported isError
    rpc_error: bool = False  # the server answered with a JSON-RPC error
    redacted: bool = False  # argument values were not recorded
    incomplete: bool = False  # no reply was recorded
    request_seen: bool = True  # False when only the result survived


@dataclass
class Completeness:
    status: str = "unknown"  # complete | incomplete | unknown
    reasons: list = field(default_factory=list)
    skipped_records: int = 0
    sessions: int = 0
    calls: int = 0
    unanswered_calls: int = 0
    lost_records: int = 0
    stream_errors: int = 0

    @property
    def complete(self) -> bool:
        return self.status == "complete"

    @property
    def incomplete(self) -> bool:
        return self.status == "incomplete"

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class EventLog:
    sessions: list = field(default_factory=list)  # one dict per run id
    catalog: dict = field(default_factory=dict)  # tool name -> full tool object, input schema included
    calls: list = field(default_factory=list)  # EventCall, in request order
    completeness: Completeness = field(default_factory=Completeness)

    def calls_for(self, run: str) -> list:
        return [c for c in self.calls if c.run == run]

    def tools_list(self) -> dict:
        """The catalog as a ``tools/list`` result: ``{"tools": [...]}``, sorted by name."""
        return {"tools": [self.catalog[name] for name in sorted(self.catalog)]}


def is_event(rec: Any) -> bool:
    """True for a record of this format, whatever its version."""
    return isinstance(rec, dict) and isinstance(rec.get("format"), str) and rec["format"].startswith("arw-events/")


def _int(value: Any) -> Optional[int]:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def assemble(records: Iterable, skipped: int = 0) -> EventLog:
    """Build an EventLog from ``(line number, record)`` pairs. Records of other formats are ignored."""
    log = EventLog()
    by_run: dict = {}
    for number, rec in records:
        if not is_event(rec):
            continue
        if rec["format"] != FORMAT or rec.get("kind") not in KINDS or _int(rec.get("seq")) is None:
            skipped += 1
            continue
        by_run.setdefault(str(rec.get("run") or "?"), []).append((number, rec))
    comp = log.completeness
    comp.skipped_records = skipped
    if skipped:
        comp.reasons.append(f"{skipped} line(s) in the file could not be read and were skipped")
    if not by_run:
        if skipped:
            comp.status = "incomplete"
        else:
            comp.reasons.append("no event records: the log carries no session information")
        return log

    counter = [0]
    for run, items in by_run.items():
        _session(log, run, items, counter)
    comp.sessions = len(log.sessions)
    comp.calls = len(log.calls)
    comp.unanswered_calls = sum(1 for c in log.calls if c.incomplete)
    for session in log.sessions:
        comp.lost_records += session["lost_records"]
        comp.stream_errors += session["stream_errors"]
        for reason in session["reasons"]:
            comp.reasons.append(f"session {session['run']}: {reason}")
    comp.status = "incomplete" if comp.reasons else "complete"
    return log


def _session(log: EventLog, run: str, items: list, counter: list) -> None:
    items.sort(key=lambda item: item[1]["seq"])
    reasons: list = []
    seqs = [rec["seq"] for _, rec in items]
    kinds = [rec["kind"] for _, rec in items]
    start = next((rec for _, rec in items if rec["kind"] == "session_start"), None)
    end = next((rec for _, rec in reversed(items) if rec["kind"] == "session_end"), None)
    if len(set(seqs)) != len(seqs):
        reasons.append("the same sequence number appears twice")
    missing = sorted(set(range(1, max(seqs) + 1)) - set(seqs))
    if missing:
        reasons.append(f"{len(missing)} record(s) missing from the sequence ({_ranges(missing)})")
    if start is None and 1 not in missing:
        reasons.append("no session_start record")
    if end is None:
        reasons.append("no session_end record: the recorder stopped before the session ended")
    lost = stream = 0
    if end is not None:
        lost = _int(end.get("lost_records")) or 0
        stream = _int(end.get("stream_errors")) or 0
        if lost:
            reasons.append(f"the recorder could not write {lost} record(s)")
        if stream:
            reasons.append(f"{stream} stream line(s) could not be read")
    elif "capture_error" in kinds:
        stream = kinds.count("capture_error")
        reasons.append(f"{stream} stream line(s) could not be read")

    requests: dict = {}
    order: list = []
    results: dict = {}
    for number, rec in items:
        kind = rec["kind"]
        if kind in ("catalog", "call_request"):
            counter[0] += 1
        if kind == "catalog" and isinstance(rec.get("tools"), list):
            for raw in rec["tools"]:
                if isinstance(raw, dict) and isinstance(raw.get("name"), str):
                    log.catalog[raw["name"]] = raw
        elif kind == "call_request":
            call_id = str(rec.get("call_id"))
            args = rec.get("arguments")
            call = EventCall(
                tool=str(rec.get("tool")),
                arguments=args if isinstance(args, dict) else {},
                ts=str(rec.get("ts") or ""),
                run=run,
                call_id=call_id,
                seq=rec["seq"],
                line=number,
                ordinal=counter[0],
                redacted=bool(rec.get("arguments_redacted")),
                incomplete=True,
            )
            requests[call_id] = call
            order.append(call)
        elif kind == "call_result":
            results[str(rec.get("call_id"))] = rec

    orphans = 0
    for call_id, rec in results.items():
        call = requests.get(call_id)
        if call is None:
            orphans += 1
            call = EventCall(tool=str(rec.get("tool")), ts=str(rec.get("ts") or ""), run=run, call_id=call_id,
                             seq=rec["seq"], ordinal=counter[0], request_seen=False)
            order.append(call)
        ok = rec.get("ok")
        call.ok = ok if isinstance(ok, bool) else None
        call.error = rec.get("error") if isinstance(rec.get("error"), str) else None
        call.result = rec.get("result") if isinstance(rec.get("result"), str) else None
        call.duration_ms = rec.get("duration_ms") if isinstance(rec.get("duration_ms"), (int, float)) else None
        call.is_error = bool(rec.get("is_error"))
        call.rpc_error = bool(rec.get("rpc_error"))
        call.incomplete = bool(rec.get("incomplete"))
    silent = 0
    for call in order:
        if call.call_id not in results:
            silent += 1
            call.ok, call.error = False, "no result was recorded"
    if silent:
        reasons.append(f"{silent} call request(s) have no result record")
    if orphans:
        reasons.append(f"{orphans} call result(s) have no request record, so their arguments are unknown")
    order.sort(key=lambda c: c.seq)
    log.calls.extend(order)
    log.sessions.append(
        {
            "run": run,
            "server_command": start.get("server_command") if start else None,
            "started": start.get("ts") if start else None,
            "ended": end.get("ts") if end else None,
            "exit_code": end.get("exit_code") if end else None,
            "records": len(items),
            "lost_records": lost,
            "stream_errors": stream,
            "reasons": reasons,
            "complete": not reasons,
        }
    )


def _ranges(numbers: list) -> str:
    spans, first, prev = [], numbers[0], numbers[0]
    for n in numbers[1:]:
        if n != prev + 1:
            spans.append((first, prev))
            first = n
        prev = n
    spans.append((first, prev))
    return ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in spans[:5]) + (", ..." if len(spans) > 5 else "")


def parse_events(text: str) -> EventLog:
    """Parse the text of an events file. Lines that are not JSON are skipped and counted."""
    pairs, skipped = [], 0
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            skipped += 1
            continue
        if isinstance(rec, dict):
            pairs.append((number, rec))
        else:
            skipped += 1
    return assemble(pairs, skipped)


def load_events(path: Any) -> EventLog:
    """Read an events file, or a folder written by ``arw record --out``."""
    p = Path(path)
    if p.is_dir():
        p = p / EVENTS_NAME
    if not p.is_file():
        raise EventsError(f"events file not found: {p}")
    return parse_events(p.read_text(encoding="utf-8-sig", errors="replace"))
