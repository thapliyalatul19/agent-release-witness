# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Internal records; source attributes must never be serialized into reports."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

Number = int | Decimal


class InputError(ValueError):
    """An invalid input or configuration; messages must never echo file contents."""


@dataclass(frozen=True)
class Span:
    trace_id: str
    span_id: str
    parent_id: str | None
    kind: str
    attrs: dict[str, Any]
    resource_attrs: dict[str, Any]
    start_ns: int | None
    end_ns: int | None
    dropped: bool = False


@dataclass(frozen=True)
class Dataset:
    spans: tuple[Span, ...]
    fingerprints: tuple[str, ...]
    duplicates: int = 0


@dataclass(frozen=True)
class Issue:
    reason: str
    metric: str | None


@dataclass
class Run:
    trace_id: str
    task: str
    metrics: dict[str, Number | None]
    models: dict[str, int] = field(default_factory=dict)
    tools: dict[str, int] = field(default_factory=dict)
    issues: list[Issue] = field(default_factory=list)
    # Grouping labels (project, model, entry point, sub-agents) set for runs read from agent transcripts.
    group: dict[str, str] = field(default_factory=dict)


METRICS = (
    "input_tokens", "output_tokens", "cached_tokens", "cache_write_tokens",
    "model_calls", "tool_calls", "retries", "wall_time_ms", "cost",
    "input_tokens_per_call", "cache_hit_ratio", "max_tool_repetitions",
)

# Session-start measurements: the first model call of a run, with plain input, cache write and cache
# read kept apart. They exist only for runs read from agent transcripts, and budgets can be set on them.
START_METRICS = ("first_call_tokens", "first_call_input", "first_call_cache_write", "first_call_cache_read")

# Session-insight measurements, only for Claude Code session transcripts and only when a budget asks for them
# (or insights were requested). Durations here have estate-wide quiet time removed. See insights.py.
TRANSCRIPT_METRICS = (
    "peak_context_tokens", "cache_read_above_threshold", "cache_write_long_tokens", "cache_write_unread_tokens",
    "cache_rewrite_tokens", "sub_agent_input_tokens", "tool_result_chars", "tool_wait_ms", "active_wall_time_ms",
)
ALL_METRICS = METRICS + START_METRICS + TRANSCRIPT_METRICS

FINDING_CODES = (
    "NO_MATCHED_TASKS", "UNMATCHED_TASK", "INSUFFICIENT_SAMPLES",
    "DATA_INCOMPLETE", "SHARED_RUN_IDS", "BUDGET_EXCEEDED",
    "MORE_MODEL_CALLS", "LONGER_PROMPTS", "CACHE_HIT_LOSS",
    "MORE_RETRIES", "MODEL_SWAP", "TOOL_REPETITION", "MORE_OUTPUT_TOKENS", "MIX_SHIFT",
)

