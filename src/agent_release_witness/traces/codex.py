# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Reader for Codex CLI session rollouts (``rollout-*.jsonl``).

Shape read, checked against Codex CLI 0.167 and 0.169 rollouts written by
``codex exec``:

* ``session_meta`` first record: ``payload.cli_version``, ``payload.id``.
* ``turn_context`` records carry ``payload.model`` for the turns after them.
* One ``token_usage_record`` per model response: ``payload.response_id`` and
  ``payload.usage`` with ``input_tokens``, ``cached_input_tokens``,
  ``cache_write_input_tokens``, ``output_tokens``, ``reasoning_output_tokens``.
  In every sampled record ``total_tokens == input_tokens + output_tokens`` and
  the cache counters are parts of ``input_tokens``, so the accounting is
  ``input_includes_cache``. Reasoning tokens are a part of ``output_tokens``.
* Tool calls are ``response_item`` records of type ``function_call`` or
  ``custom_tool_call`` (``name``, ``call_id``) and their outputs are
  ``function_call_output`` or ``custom_tool_call_output`` with the same ``call_id``.

The rollout does not carry a success flag for tool calls in these versions, so
the outcome of every tool call is reported as unknown, never as success. Other
Codex versions are read with the same rules and flagged in the notes.
"""

from __future__ import annotations

from pathlib import Path
from typing import Dict, Optional

from .common import finish_interval, read_jsonl
from .model import (INPUT_INCLUDES_CACHE, ModelCall, Provenance, RunRecord, ToolCall,
                    TraceFormatError, clean_label, count, iso_to_ns)

FORMAT = "codex-rollout"
VERIFIED_VERSIONS = ("0.167", "0.169")
_CALLS = {"function_call", "custom_tool_call"}
_OUTPUTS = {"function_call_output", "custom_tool_call_output"}


def looks_like_rollout(records) -> Optional[str]:
    """Return the version field seen (or ``""``) if these records start a Codex rollout."""
    for _, record in records:
        payload = record.get("payload")
        if record.get("type") == "session_meta" and isinstance(payload, dict) and (
                "cli_version" in payload or "originator" in payload):
            return clean_label(payload.get("cli_version"), 32) or ""
    return None


def read_rollout(path) -> RunRecord:
    """Read one Codex rollout file into a RunRecord."""
    path = Path(path)
    records, digest, bad = read_jsonl(path)
    version = looks_like_rollout(records)
    if version is None:
        raise TraceFormatError("Not a Codex rollout (no session_meta record found).")
    run = RunRecord(format=FORMAT, format_version=version or None, session_id=None,
                    source_file=path.name, provider="openai", source_sha256=(digest,))
    model: Optional[str] = None
    calls: Dict[str, ModelCall] = {}
    tools: Dict[str, ToolCall] = {}
    stamps = []
    for line, record in records:
        ts = iso_to_ns(record.get("timestamp"))
        if ts is not None:
            stamps.append(ts)
        payload = record.get("payload") if isinstance(record.get("payload"), dict) else {}
        kind = record.get("type")
        if kind == "session_meta" and run.session_id is None:
            run.session_id = clean_label(payload.get("id") or payload.get("session_id"), 64)
        elif kind == "turn_context":
            model = clean_label(payload.get("model"), 80) or model
        elif kind == "token_usage_record":
            usage = payload.get("usage")
            usage = usage if isinstance(usage, dict) else {}
            rid = payload.get("response_id")
            rid = rid if isinstance(rid, str) and rid else f"line:{line}"
            input_tokens = count(usage.get("input_tokens"))
            read, write = count(usage.get("cached_input_tokens")), count(usage.get("cache_write_input_tokens"))
            notes = []
            if input_tokens is not None and (read or 0) + (write or 0) > input_tokens:
                notes.append("cache counters exceed input tokens; cache counters treated as unknown")
                read = write = None
            calls[rid] = ModelCall(
                call_id=rid, model=model, start_ns=ts, end_ns=ts, timing_basis="single record timestamp",
                input_tokens=input_tokens, cache_read_tokens=read, cache_creation_tokens=write,
                output_tokens=count(usage.get("output_tokens")),
                reasoning_tokens=count(usage.get("reasoning_output_tokens")),
                accounting=INPUT_INCLUDES_CACHE, provenance=Provenance(path.name, (line,)),
                notes=tuple(notes))
        elif kind == "response_item":
            item = payload.get("type")
            call_id = payload.get("call_id")
            if item in _CALLS and isinstance(call_id, str) and call_id not in tools:
                tools[call_id] = ToolCall(
                    tool_id=call_id, name=clean_label(payload.get("name"), 120), start_ns=ts, end_ns=ts,
                    is_error=None, provenance=Provenance(path.name, (line,)),
                    notes=("this rollout format records no tool success flag",))
            elif item in _OUTPUTS and isinstance(call_id, str) and call_id in tools:
                tool = tools[call_id]
                if ts is not None and tool.start_ns is not None and ts >= tool.start_ns:
                    tool.end_ns = ts
                tool.provenance = Provenance(path.name, tool.provenance.lines + (line,))
    if not calls:
        raise TraceFormatError(
            f"Detected {FORMAT} (version field seen: {version or 'none'}) but it holds no token_usage_record "
            "entries, so no model usage can be read.")
    run.model_calls = list(calls.values())
    run.tool_calls = list(tools.values())
    finish_interval(run, stamps)
    run.wall_time_basis = "first to last record"
    if bad:
        run.notes.append(f"{bad} unreadable line(s) were skipped")
    if not (version or "").startswith(VERIFIED_VERSIONS):
        run.notes.append("version field is outside the versions this reader was checked against "
                         f"({', '.join(VERIFIED_VERSIONS)}); results are read with the same rules")
    return run
