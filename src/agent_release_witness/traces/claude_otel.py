# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Reader for the OpenTelemetry trace export that Claude Code writes itself.

The export holds OTLP/JSON batches (one per line, or one document). Claude Code
names its spans ``claude_code.interaction`` (the root of one run),
``claude_code.llm_request``, ``claude_code.tool`` and
``claude_code.tool.execution``, and its own attribute names (``input_tokens``,
``cache_read_tokens``, ``cache_creation_tokens``, ``tool_name``, ``success``).

Rules, matching the hand conversion this replaces: one run per trace that has an
``interaction`` root (side requests such as title generation have none and are
dropped, and counted); a tool is an error when its execution span says it
failed; a repeat of the same tool right after its own failure is attempt 2, 3,
...; plain input EXCLUDES cache traffic. Account, organisation, e-mail, host and
prompt attributes are never read.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .common import MAX_FILE_BYTES, assign_tool_attempts, finish_interval, read_jsonl
from .model import (INPUT_EXCLUDES_CACHE, ModelCall, Provenance, RunRecord, ToolCall,
                    TraceFormatError, clean_label, count)

FORMAT = "claude-code-otel"
PREFIX = "claude_code."


def _attr(attrs, key):
    if not isinstance(attrs, list):
        return None
    for item in attrs:
        if isinstance(item, dict) and item.get("key") == key and isinstance(item.get("value"), dict):
            value = item["value"]
            for kind in ("stringValue", "intValue", "boolValue", "doubleValue"):
                if kind in value:
                    raw = value[kind]
                    if kind == "intValue":
                        try:
                            return int(raw)
                        except (TypeError, ValueError):
                            return None
                    return raw
    return None


def _ns(value) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _span_names(doc) -> list:
    names = []
    for group in doc.get("resourceSpans", []) if isinstance(doc, dict) else []:
        for scope in (group.get("scopeSpans") or group.get("instrumentationLibrarySpans") or []) \
                if isinstance(group, dict) else []:
            for span in scope.get("spans", []) if isinstance(scope, dict) else []:
                if isinstance(span, dict) and isinstance(span.get("name"), str):
                    names.append(span["name"])
    return names


def looks_like_otel(records) -> Optional[str]:
    """Return the version field seen (or ``""``) if these records hold Claude Code spans."""
    for _, record in records:
        if any(name.startswith(PREFIX) for name in _span_names(record)):
            for group in record.get("resourceSpans", []):
                version = _attr((group.get("resource") or {}).get("attributes"), "service.version")
                if isinstance(version, str):
                    return clean_label(version, 32) or ""
            return ""
    return None


def _documents(path: Path) -> Tuple[List[Tuple[int, dict]], str]:
    records, digest, bad = read_jsonl(path)
    if records and not bad:
        return records, digest
    try:
        if path.stat().st_size <= MAX_FILE_BYTES:
            data = json.loads(path.read_bytes().decode("utf-8-sig"))
            docs = data if isinstance(data, list) else [data]
            return [(1, d) for d in docs if isinstance(d, dict)], digest
    except (OSError, ValueError, RecursionError):
        pass
    return records, digest


def read_otel(path) -> List[RunRecord]:
    """Read a Claude Code OpenTelemetry export into one RunRecord per agent run it holds."""
    path = Path(path)
    documents, digest = _documents(path)
    spans: Dict[str, tuple] = {}
    versions: List[str] = []
    for line, doc in documents:
        for group in doc.get("resourceSpans", []) if isinstance(doc.get("resourceSpans"), list) else []:
            if not isinstance(group, dict):
                continue
            version = _attr((group.get("resource") or {}).get("attributes"), "service.version")
            if isinstance(version, str) and clean_label(version, 32) not in versions:
                versions.append(clean_label(version, 32))
            for scope in group.get("scopeSpans") or group.get("instrumentationLibrarySpans") or []:
                for span in scope.get("spans", []) if isinstance(scope, dict) else []:
                    sid = span.get("spanId") if isinstance(span, dict) else None
                    if isinstance(sid, str) and sid not in spans:
                        spans[sid] = (line, span)
    if not spans:
        raise TraceFormatError("Not a Claude Code OpenTelemetry export (no spans found).")
    by_trace: Dict[str, list] = {}
    for sid, (line, span) in spans.items():
        by_trace.setdefault(span.get("traceId"), []).append((line, span))
    runs: List[RunRecord] = []
    dropped = 0
    for trace_id, items in by_trace.items():
        roots = [(ln, s) for ln, s in items if s.get("name") == PREFIX + "interaction"]
        if not roots:
            dropped += 1
            continue
        items.sort(key=lambda it: _ns(it[1].get("startTimeUnixNano")) or 0)
        failed_exec = {s.get("parentSpanId") for _, s in items
                       if s.get("name") == PREFIX + "tool.execution"
                       and _attr(s.get("attributes"), "success") is False}
        run = RunRecord(format=FORMAT, format_version=", ".join(versions[:3]) or None,
                        session_id=trace_id if isinstance(trace_id, str) else None,
                        source_file=path.name, provider="anthropic", source_sha256=(digest,))
        for line, span in items:
            attrs = span.get("attributes")
            start, end = _ns(span.get("startTimeUnixNano")), _ns(span.get("endTimeUnixNano"))
            prov = Provenance(path.name, (line,))
            if span.get("name") == PREFIX + "llm_request":
                ok = _attr(attrs, "success")
                attempt = count(_attr(attrs, "attempt"))
                run.model_calls.append(ModelCall(
                    call_id=str(span.get("spanId")), model=clean_label(_attr(attrs, "model"), 80),
                    start_ns=start, end_ns=end, timing_basis="span start and end",
                    input_tokens=count(_attr(attrs, "input_tokens")),
                    cache_read_tokens=count(_attr(attrs, "cache_read_tokens")),
                    cache_creation_tokens=count(_attr(attrs, "cache_creation_tokens")),
                    output_tokens=count(_attr(attrs, "output_tokens")), reasoning_tokens=None,
                    accounting=INPUT_EXCLUDES_CACHE, provenance=prov, attempt=attempt,
                    success=ok if isinstance(ok, bool) else None))
            elif span.get("name") == PREFIX + "tool":
                run.tool_calls.append(ToolCall(
                    tool_id=str(span.get("spanId")), name=clean_label(_attr(attrs, "tool_name"), 120),
                    start_ns=start, end_ns=end, is_error=span.get("spanId") in failed_exec,
                    provenance=prov))
        assign_tool_attempts(run.tool_calls)
        root = roots[0][1]
        finish_interval(run, [_ns(root.get("startTimeUnixNano")), _ns(root.get("endTimeUnixNano"))])
        run.wall_time_basis = "the claude_code.interaction span"
        runs.append(run)
    if not runs:
        raise TraceFormatError(
            f"Detected {FORMAT} (version field seen: {versions[0] if versions else 'none'}) "
            "but no claude_code.interaction span marks a run.")
    if dropped:
        for run in runs:
            run.notes.append(f"{dropped} trace(s) without an interaction root (side requests) were dropped")
    return runs
