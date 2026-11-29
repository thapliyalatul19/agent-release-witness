# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Measure explicitly identified task repetitions without reading payload text."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from decimal import Decimal, localcontext
from typing import Any

from .config import PriceBook
from .model import ALL_METRICS, Dataset, InputError, Issue, Run, Span

TASK_ATTRIBUTE = "agentcostwitness.task_id"
RETRY_ATTRIBUTE = "agentcostwitness.retry"
ATTEMPT_ATTRIBUTE = "agentcostwitness.attempt"
INPUT_KEYS = ("gen_ai.usage.input_tokens", "gen_ai.usage.prompt_tokens")
OUTPUT_KEYS = ("gen_ai.usage.output_tokens", "gen_ai.usage.completion_tokens")
READ_KEYS = ("gen_ai.usage.cache_read.input_tokens",)
WRITE_KEYS = ("gen_ai.usage.cache_write.input_tokens", "gen_ai.usage.cache_creation.input_tokens")
MODEL_OPS = {"chat", "text_completion", "generate_content"}
AGENT_OPS = {"invoke_agent", "invoke_workflow", "invoke_runner", "create_agent", "plan", "fetch_response", "execute_tool"}
MODEL_METRICS = {"input_tokens", "output_tokens", "cached_tokens", "cache_write_tokens", "model_calls", "cost", "input_tokens_per_call", "cache_hit_ratio", "retries"}


@dataclass
class Measurement:
    runs: list[Run] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)
    unassigned_runs: int = 0


def _counter(attrs: dict[str, Any], keys: tuple[str, ...]) -> int | None:
    values = []
    for key in keys:
        if key not in attrs:
            continue
        value = attrs[key]
        if isinstance(value, str) and value.isascii() and value.isdecimal() and len(value) <= 16:
            value = int(value)
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 9_007_199_254_740_991:
            raise InputError("A usage counter must be a nonnegative exact integer within the supported range.")
        values.append(value)
    if len(set(values)) > 1:
        raise InputError("Equivalent usage attributes disagree; fix the export before comparing it.")
    return values[0] if values else None


def _label(attrs: dict[str, Any], keys: tuple[str, ...]) -> str | None:
    for key in keys:
        if key in attrs:
            value = attrs[key]
            if not isinstance(value, str) or not value.strip() or len(value) > 4096:
                raise InputError("An identity attribute must be a nonempty string of at most 4096 characters.")
            return value
    return None


def _is_model(span: Span) -> bool:
    op = span.attrs.get("gen_ai.operation.name")
    if span.kind not in {"CLIENT", "INTERNAL", "UNSPECIFIED"} or op in AGENT_OPS:
        return False
    if op in MODEL_OPS:
        return True
    # Historical GenAI instrumentation often omitted the operation name.
    return op is None and any(key in span.attrs for key in (*INPUT_KEYS, *OUTPUT_KEYS, "gen_ai.request.model", "gen_ai.response.model"))


def _nested(selected: list[Span], by_id: dict[str, Span]) -> bool:
    ids = {span.span_id for span in selected}
    for span in selected:
        parent = span.parent_id
        visited = set()
        while parent in by_id and parent not in visited:
            if parent in ids:
                return True
            visited.add(parent)
            parent = by_id[parent].parent_id
    return False


def _sum(values: list[int | Decimal | None]) -> int | Decimal | None:
    return None if any(value is None for value in values) else sum(values)  # type: ignore[arg-type]


def _cost(inp: int | None, out: int | None, read: int | None, write: int | None,
          rates: dict[str, Decimal] | None, prices: PriceBook | None) -> tuple[Decimal | None, str | None]:
    if prices is None:
        return None, "no_price_file"
    if rates is None:
        return None, "unknown_model_price"
    if inp is None or out is None:
        return None, "missing_token_usage"
    # Equal prices make the cache split irrelevant to this particular estimate.
    flat = rates.get("cache_read_per_million") == rates["input_per_million"] == rates.get("cache_write_per_million")
    if flat:
        return (inp * rates["input_per_million"] + out * rates["output_per_million"]) / 1_000_000, None
    assumed = read is None or write is None
    if assumed and prices.missing_cache == "unknown":
        return None, "missing_cache_usage"
    read = 0 if read is None else read
    write = 0 if write is None else write
    if (read and "cache_read_per_million" not in rates) or (write and "cache_write_per_million" not in rates):
        return None, "missing_cache_price"
    value = ((inp - read - write) * rates["input_per_million"]
             + read * rates.get("cache_read_per_million", Decimal(0))
             + write * rates.get("cache_write_per_million", Decimal(0))
             + out * rates["output_per_million"]) / 1_000_000
    return value, "cache_assumed_zero" if assumed else None


def _retry(span: Span, retry_attribute: str, attempt_attribute: str) -> int | None:
    marker = span.attrs.get(retry_attribute)
    if retry_attribute in span.attrs and not isinstance(marker, bool):
        raise InputError("The configured retry attribute must be a boolean.")
    attempt = _counter(span.attrs, (attempt_attribute,))
    if attempt == 0:
        raise InputError("Attempt ordinals start at one.")
    if attempt is not None and marker is not None and (attempt > 1) != marker:
        raise InputError("Retry marker and attempt ordinal disagree.")
    if marker is not None:
        return int(marker)
    return int(attempt > 1) if attempt is not None else None


def _run(trace: list[Span], task: str, prices: PriceBook | None,
         retry_attribute: str, attempt_attribute: str) -> Run:
    metrics: dict[str, int | Decimal | None] = {key: None for key in ALL_METRICS}
    run = Run(trace[0].trace_id, task, metrics)
    by_id = {span.span_id: span for span in trace}
    roots = [span for span in trace if span.parent_id is None]
    if any(span.parent_id and span.parent_id not in by_id for span in trace):
        run.issues.append(Issue("missing_parent_span", None))
    if len(roots) != 1:
        run.issues.append(Issue("ambiguous_run_boundary", None))
    if any(span.dropped for span in trace):
        run.issues.append(Issue("dropped_telemetry", None))
    if len(roots) == 1 and roots[0].start_ns is not None and roots[0].end_ns is not None:
        root = roots[0]
        if any((s.start_ns is not None and s.start_ns < root.start_ns)
               or (s.end_ns is not None and s.end_ns > root.end_ns) for s in trace):
            run.issues.append(Issue("span_outside_run_interval", None))
        else:
            metrics["wall_time_ms"] = Decimal(root.end_ns - root.start_ns) / 1_000_000
    if metrics["wall_time_ms"] is None:
        run.issues.append(Issue("missing_run_timing", "wall_time_ms"))

    model_spans = [span for span in trace if _is_model(span)]
    tool_spans = [span for span in trace if span.attrs.get("gen_ai.operation.name") == "execute_tool"
                  and span.kind in {"CLIENT", "INTERNAL", "UNSPECIFIED"}]
    unsupported = [span for span in trace if span.kind != "SERVER"
                   and span.attrs.get("gen_ai.operation.name") not in MODEL_OPS | AGENT_OPS | {None}
                   and any(key in span.attrs for key in (*INPUT_KEYS, *OUTPUT_KEYS, "gen_ai.request.model", "gen_ai.response.model"))]
    if unsupported:
        run.issues.append(Issue("unsupported_model_operation", None))
    metrics["model_calls"] = len(model_spans)
    metrics["tool_calls"] = len(tool_spans)
    if not model_spans:
        run.issues.append(Issue("no_supported_model_spans", None))

    inputs, outputs, reads, writes, costs = [], [], [], [], []
    for span in model_spans:
        attrs = span.attrs
        inp, out = _counter(attrs, INPUT_KEYS), _counter(attrs, OUTPUT_KEYS)
        read, write = _counter(attrs, READ_KEYS), _counter(attrs, WRITE_KEYS)
        if inp is not None and (read or 0) + (write or 0) > inp:
            raise InputError("Cache read and write tokens exceed total input tokens; these counters must be subsets.")
        inputs.append(inp)
        outputs.append(out)
        reads.append(read)
        writes.append(write)
        model = _label(attrs, ("gen_ai.response.model", "gen_ai.request.model"))
        if ("gen_ai.provider.name" in attrs and "gen_ai.system" in attrs
                and attrs["gen_ai.provider.name"] != attrs["gen_ai.system"]):
            raise InputError("Equivalent provider identity attributes disagree.")
        provider = _label(attrs, ("gen_ai.provider.name", "gen_ai.system"))
        if model is not None:
            identity = f"{provider}/{model}" if provider else model
            run.models[identity] = run.models.get(identity, 0) + 1
        rates = prices.lookup(provider, model) if prices else None
        money, reason = _cost(inp, out, read, write, rates, prices)
        costs.append(money)
        if reason:
            run.issues.append(Issue(reason, "cost"))
    for key, values in (("input_tokens", inputs), ("output_tokens", outputs),
                        ("cached_tokens", reads), ("cache_write_tokens", writes), ("cost", costs)):
        metrics[key] = _sum(values) if model_spans else None
        if metrics[key] is None and key != "cost":
            run.issues.append(Issue("missing_usage_counter", key))
    if metrics["input_tokens"] is not None and model_spans:
        metrics["input_tokens_per_call"] = Decimal(metrics["input_tokens"]) / len(model_spans)
        if metrics["cached_tokens"] is not None:
            metrics["cache_hit_ratio"] = (Decimal(metrics["cached_tokens"]) / Decimal(metrics["input_tokens"])) if metrics["input_tokens"] else Decimal(0)

    retried = [_retry(span, retry_attribute, attempt_attribute) for span in model_spans + tool_spans]
    metrics["retries"] = _sum(retried) if retried else None
    if metrics["retries"] is None:
        run.issues.append(Issue("retry_instrumentation_missing", "retries"))
    tool_names = [_label(span.attrs, ("gen_ai.tool.name",)) for span in tool_spans]
    run.tools = dict(Counter(name for name in tool_names if name is not None))
    if all(name is not None for name in tool_names):
        metrics["max_tool_repetitions"] = max(run.tools.values(), default=0)
    else:
        run.issues.append(Issue("tool_identity_missing", "max_tool_repetitions"))

    if _nested(model_spans, by_id):
        for key in MODEL_METRICS:
            metrics[key] = None
        run.issues.append(Issue("nested_model_spans", None))
    if _nested(tool_spans, by_id):
        for key in ("tool_calls", "max_tool_repetitions", "retries"):
            metrics[key] = None
        run.issues.append(Issue("nested_tool_spans", "tool_calls"))
    # A partial trace may supply useful lower-bound observations, but cannot
    # establish any whole-task budget. Keep its numeric observations visible.
    run.issues = list(dict.fromkeys(run.issues))
    return run


def _measure(dataset: Dataset, prices: PriceBook | None, *, task_attribute: str = TASK_ATTRIBUTE,
             retry_attribute: str = RETRY_ATTRIBUTE, attempt_attribute: str = ATTEMPT_ATTRIBUTE) -> Measurement:
    traces: dict[str, list[Span]] = defaultdict(list)
    for span in dataset.spans:
        traces[span.trace_id].append(span)
    result = Measurement()
    for trace_id in sorted(traces):
        trace = traces[trace_id]
        identities: set[str] = set()
        for span in trace:
            for attrs in (span.resource_attrs, span.attrs):
                if task_attribute in attrs:
                    value = _label(attrs, (task_attribute,))
                    if value is not None:
                        identities.add(value)
        if len(identities) != 1:
            result.unassigned_runs += 1
            result.issues.append(Issue("missing_task_identity" if not identities else "ambiguous_task_identity", None))
            continue
        result.runs.append(_run(trace, next(iter(identities)), prices, retry_attribute, attempt_attribute))
    return result


def measure(dataset: Dataset, prices: PriceBook | None, *, task_attribute: str = TASK_ATTRIBUTE,
            retry_attribute: str = RETRY_ATTRIBUTE, attempt_attribute: str = ATTEMPT_ATTRIBUTE) -> Measurement:
    with localcontext() as context:
        context.prec = 64
        return _measure(dataset, prices, task_attribute=task_attribute,
                        retry_attribute=retry_attribute, attempt_attribute=attempt_attribute)

