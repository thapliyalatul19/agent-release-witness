# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Read tool-call logs.

Four formats are detected by content, so a folder of mixed logs can be audited:

1. A ``grantwitness tap`` log: JSON lines, one per finished call, plus one
   ``{"kind": "catalog"}`` line per ``tools/list`` reply the agent received.
2. A ``statewitness tap`` log: the same call lines, with no catalog lines.
3. A raw MCP JSON-RPC log: one message per line. ``tools/call`` requests are
   paired with their replies, and ``tools/list`` replies give the catalog.
4. A CallWitness corpus: ``{"version": 1, "calls": [{"tool", "arguments"}]}``.
5. An ``arw record`` log (``events.ndjson``), which ``grantwitness tap`` also
   writes now: versioned records with the full tool catalog, each call's
   request and result, and a session end. It is the only format that says
   whether the recording is whole: see ``LogData.completeness``.

Formats can be mixed in one file. ``LogData.catalog`` keeps the compact view
of each tool that the audit needs. ``LogData.catalog_full`` keeps the whole
tool object, input schema included, for logs that carry it.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from agent_release_witness.events import Completeness, assemble, is_event

from .catalog import slim


class LogError(ValueError):
    """A log file is missing or unreadable."""


@dataclass
class Call:
    tool: str
    arguments: dict = field(default_factory=dict)
    ok: Optional[bool] = None  # None when the log does not record the outcome
    error: Optional[str] = None
    ts: str = ""
    source: str = ""
    line: int = 0
    redacted: bool = False  # recorded with argument names only

    @property
    def where(self) -> str:
        return f"{self.source}:{self.line}"


@dataclass
class LogData:
    calls: list = field(default_factory=list)
    catalog: dict = field(default_factory=dict)  # name -> raw tool, union of every catalog line
    catalog_views: list = field(default_factory=list)  # (source, frozenset of names) per log that had one
    unreadable: dict = field(default_factory=dict)  # source -> count of records that were skipped
    sources: list = field(default_factory=list)
    catalog_full: dict = field(default_factory=dict)  # name -> whole tool object, input schema included
    completeness: dict = field(default_factory=dict)  # source -> Completeness (status complete|incomplete|unknown)

    @property
    def incomplete(self) -> list:
        """The sources whose recording is known to be cut short or to have lost records."""
        return [source for source, report in self.completeness.items() if report.status == "incomplete"]


def _records(text: str) -> list:
    """Return (line number, parsed value or None) for every record in the file."""
    stripped = text.strip()
    if not stripped:
        return []
    if stripped[0] in "{[":
        try:
            whole = json.loads(stripped)
        except ValueError:
            whole = None
        else:
            if isinstance(whole, dict) and isinstance(whole.get("calls"), list):
                return [(i, _corpus_call(c)) for i, c in enumerate(whole["calls"], 1)]
            if isinstance(whole, list):
                return list(enumerate(whole, 1))
            if isinstance(whole, dict) and isinstance(whole.get("tools"), list) and "kind" not in whole:
                raise LogError("this is a tool catalog, not a call log. Pass it with --catalog.")
            return [(1, whole)]
    out = []
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            out.append((number, json.loads(line)))
        except ValueError:
            out.append((number, None))
    return out


def _corpus_call(item: Any) -> Any:
    if isinstance(item, dict) and isinstance(item.get("tool"), str):
        return {"tool": item["tool"], "arguments": item.get("arguments"), "ok": None}
    return None


def _key(value: Any) -> str:
    return json.dumps(value, sort_keys=True, default=str)


def read_log(path: Any, data: LogData) -> None:
    p = Path(path)
    if not p.is_file():
        raise LogError(f"call log not found: {p}")
    source = p.name
    try:
        records = _records(p.read_text(encoding="utf-8-sig", errors="replace"))
    except LogError as exc:
        raise LogError(f"{p}: {exc}") from None
    data.sources.append(source)
    pending_calls: dict = {}
    pending_lists: set = set()
    seen: set = set()
    bad = 0
    events: list = []
    legacy = 0
    legacy_unanswered = 0

    def add_catalog(tools: Any) -> None:
        for raw in tools if isinstance(tools, list) else []:
            if isinstance(raw, dict) and isinstance(raw.get("name"), str):
                data.catalog[raw["name"]] = slim(raw)
                seen.add(raw["name"])

    for number, rec in records:
        if not isinstance(rec, dict):
            bad += 1
            continue
        if is_event(rec):
            events.append((number, rec))
            continue
        legacy += 1
        if rec.get("incomplete") is True:
            legacy_unanswered += 1
        if rec.get("kind") == "catalog":
            add_catalog(rec.get("tools"))
        elif "jsonrpc" in rec:
            method = rec.get("method")
            if method == "tools/call" and "id" in rec:
                params = rec.get("params") if isinstance(rec.get("params"), dict) else {}
                if not isinstance(params.get("name"), str):
                    bad += 1
                    continue
                call = Call(params["name"], _args(params.get("arguments")), None, None, "", source, number)
                data.calls.append(call)
                pending_calls[_key(rec["id"])] = call
            elif method == "tools/list" and "id" in rec:
                pending_lists.add(_key(rec["id"]))
            elif method is None and "id" in rec:
                key = _key(rec["id"])
                result = rec.get("result")
                if key in pending_lists and isinstance(result, dict):
                    add_catalog(result.get("tools"))
                call = pending_calls.pop(key, None)
                if call is not None:
                    if "error" in rec:
                        err = rec["error"]
                        call.ok = False
                        call.error = str(err.get("message") if isinstance(err, dict) else err)
                    else:
                        call.ok = not (isinstance(result, dict) and bool(result.get("isError")))
        elif isinstance(rec.get("tool"), str):
            ok = rec.get("ok")
            data.calls.append(
                Call(
                    rec["tool"],
                    _args(rec.get("arguments")),
                    ok if isinstance(ok, bool) else None,
                    rec.get("error") if isinstance(rec.get("error"), str) else None,
                    str(rec.get("ts") or ""),
                    source,
                    number,
                    bool(rec.get("arguments_redacted")),
                )
            )
        else:
            bad += 1
    if events:
        log = assemble(events, bad)
        for name, raw in log.catalog.items():
            data.catalog[name] = slim(raw)
            data.catalog_full[name] = raw
            seen.add(name)
        for item in log.calls:
            data.calls.append(
                Call(item.tool, _args(item.arguments), item.ok, item.error, item.ts, source, item.line or item.ordinal, item.redacted)
            )
        data.completeness[source] = log.completeness
    else:
        report = Completeness(calls=sum(1 for c in data.calls if c.source == source))
        report.reasons.append("an older log format: it carries no session records, so it cannot show whether it is whole")
        if legacy_unanswered:
            report.status = "incomplete"
            report.unanswered_calls = legacy_unanswered
            report.reasons.append(f"{legacy_unanswered} call(s) got no response")
        data.completeness[source] = report
    if seen:
        data.catalog_views.append((source, frozenset(seen)))
    if bad:
        data.unreadable[source] = bad


def _args(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def read_logs(paths: list) -> LogData:
    data = LogData()
    for path in paths:
        read_log(path, data)
    return data
