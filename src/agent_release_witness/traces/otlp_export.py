# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Write a RunRecord as an OTLP/JSON trace with OpenTelemetry GenAI attribute names.

Both the cost tool and the forensics tool read that shape, so a transcript
reaches them through the same document an instrumented agent would have
exported.

Token rules: ``gen_ai.usage.input_tokens`` is the TOTAL input (plain input plus
cache reads plus cache writes) and the two cache counters are subsets of it,
which is how the cost tool reads them. When a total cannot be computed because
a part is unknown, the attribute is left out so the cost tool reports the
measurement as missing instead of reading a partial number as the total. A
counter the source did not contain is never written as zero.
"""

from __future__ import annotations

import hashlib
from typing import Optional

from .model import RunRecord

SOURCE_ATTRIBUTE = "agent_release_witness.source"
TASK_ATTRIBUTE = "agentcostwitness.task_id"
_SERVICE = {"anthropic": "claude-code", "openai": "codex"}


def _value(value):
    if isinstance(value, bool):
        return {"boolValue": value}
    if isinstance(value, int):
        return {"intValue": str(value)}
    return {"stringValue": str(value)}


def _attrs(**items):
    return [{"key": k.replace("__", "."), "value": _value(v)} for k, v in items.items() if v is not None]


def _ids(run: RunRecord):
    seed = "|".join([run.format, str(run.session_id), *run.source_sha256])
    trace = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:32]

    def span(n: int) -> str:
        return hashlib.sha256(f"{trace}|{n}".encode("utf-8")).hexdigest()[:16]
    return trace, span


def _times(start: Optional[int], end: Optional[int]) -> dict:
    if start is not None and end is not None and end < start:
        start = end
    out = {}
    if start is not None:
        out["startTimeUnixNano"] = str(start)
    if end is not None:
        out["endTimeUnixNano"] = str(end)
    return out


def to_otlp(run: RunRecord, task_id: Optional[str] = None) -> dict:
    """The run as one OTLP/JSON document. ``task_id`` sets the cost tool's task identity."""
    trace, span_id = _ids(run)
    root_id = span_id(0)
    spans = [{"traceId": trace, "spanId": root_id, "name": "agent.run", "kind": 1,
              "attributes": _attrs(**{"agent_release_witness__format": run.format,
                                      "agent_release_witness__format_version": run.format_version}),
              **_times(run.start_ns, run.end_ns)}]
    number = 0
    provider = run.provider
    for call in run.model_calls:
        number += 1
        attrs = _attrs(**{
            "gen_ai__operation__name": "chat", "gen_ai__provider__name": provider,
            "gen_ai__request__model": call.model, "gen_ai__response__model": call.model,
            "gen_ai__usage__input_tokens": call.total_input_tokens,
            "gen_ai__usage__output_tokens": call.output_tokens,
            "gen_ai__usage__cache_read__input_tokens": call.cache_read_tokens,
            "gen_ai__usage__cache_write__input_tokens": call.cache_creation_tokens,
            "gen_ai__usage__reasoning__output_tokens": call.reasoning_tokens,
            "agentcostwitness__attempt": call.attempt,
            "agent_release_witness__call_kind": call.kind,
            "agent_release_witness__sidechain": call.sidechain,
            "agent_release_witness__usage_accounting": call.accounting,
            SOURCE_ATTRIBUTE.replace(".", "__"): call.provenance.label(),
        })
        item = {"traceId": trace, "spanId": span_id(number), "parentSpanId": root_id,
                "name": f"chat {call.model}" if call.model else "chat", "kind": 3, "attributes": attrs,
                **_times(call.start_ns, call.end_ns)}
        if call.success is False:
            item["status"] = {"code": 2, "message": "model request failed"}
        spans.append(item)
    for tool in run.tool_calls:
        number += 1
        attrs = _attrs(**{
            "gen_ai__operation__name": "execute_tool", "gen_ai__tool__name": tool.name,
            "agentcostwitness__attempt": tool.attempt,
            "error__type": "tool_error" if tool.is_error else None,
            "agent_release_witness__sidechain": tool.sidechain,
            SOURCE_ATTRIBUTE.replace(".", "__"): tool.provenance.label(),
        })
        item = {"traceId": trace, "spanId": span_id(number), "parentSpanId": root_id,
                "name": f"execute_tool {tool.name}" if tool.name else "execute_tool", "kind": 1,
                "attributes": attrs, **_times(tool.start_ns, tool.end_ns)}
        if tool.is_error:
            item["status"] = {"code": 2, "message": "tool call failed"}
        spans.append(item)
    resource = _attrs(**{"service__name": _SERVICE.get(provider or "", "agent"),
                         TASK_ATTRIBUTE.replace(".", "__"): task_id})
    return {"resourceSpans": [{"resource": {"attributes": resource},
                               "scopeSpans": [{"scope": {"name": "agent_release_witness.traces"},
                                               "spans": spans}]}]}
