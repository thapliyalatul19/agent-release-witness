# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""A neutral, in-memory record of one agent run, whatever wrote the trace.

Rules that every reader follows:

* A measurement the source does not contain is ``None`` and is listed by
  :meth:`RunRecord.missing_measurements`. It is never turned into zero.
* Token counters are kept exactly as the source reports them. Cache reads and
  cache writes are separate fields. ``accounting`` says whether the source's
  plain input counter already contains the cache counters
  (``input_includes_cache``, OpenAI and Codex style) or not
  (``input_excludes_cache``, Anthropic style). Nothing is folded together here.
* Every call keeps the file name and line numbers it came from. Prompt text and
  tool arguments are never read into the record.
"""

from __future__ import annotations

import re
from calendar import timegm
from dataclasses import dataclass, field
from typing import Optional, Tuple

INPUT_EXCLUDES_CACHE = "input_excludes_cache"
INPUT_INCLUDES_CACHE = "input_includes_cache"


class TraceFormatError(ValueError):
    """The input is not a trace this package can read. Messages never echo contents."""


@dataclass(frozen=True)
class Provenance:
    """Where a record came from: a file base name and one-based line numbers."""

    file: str
    lines: Tuple[int, ...] = ()

    def label(self) -> str:
        if not self.lines:
            return self.file
        shown = ",".join(str(n) for n in self.lines[:3])
        return f"{self.file}:{shown}" + ("+" if len(self.lines) > 3 else "")


@dataclass
class ModelCall:
    call_id: str
    model: Optional[str]
    start_ns: Optional[int]
    end_ns: Optional[int]
    timing_basis: str
    input_tokens: Optional[int]
    cache_read_tokens: Optional[int]
    cache_creation_tokens: Optional[int]
    output_tokens: Optional[int]
    reasoning_tokens: Optional[int]
    accounting: str
    provenance: Provenance
    kind: str = "main"  # "main" or "advisor"
    sidechain: bool = False
    agent_id: Optional[str] = None
    attempt: Optional[int] = None
    success: Optional[bool] = None
    notes: Tuple[str, ...] = ()

    @property
    def total_input_tokens(self) -> Optional[int]:
        """All input tokens including cache traffic, or None when any part is unknown."""
        if self.input_tokens is None:
            return None
        if self.accounting == INPUT_INCLUDES_CACHE:
            return self.input_tokens
        if self.cache_read_tokens is None or self.cache_creation_tokens is None:
            return None
        return self.input_tokens + self.cache_read_tokens + self.cache_creation_tokens


@dataclass
class ToolCall:
    tool_id: str
    name: Optional[str]
    start_ns: Optional[int]
    end_ns: Optional[int]
    is_error: Optional[bool]  # None: the source did not record an outcome
    provenance: Provenance
    sidechain: bool = False
    agent_id: Optional[str] = None
    attempt: Optional[int] = None
    notes: Tuple[str, ...] = ()


@dataclass
class RunRecord:
    format: str
    format_version: Optional[str]
    session_id: Optional[str]
    source_file: str
    provider: Optional[str]
    model_calls: list = field(default_factory=list)
    tool_calls: list = field(default_factory=list)
    start_ns: Optional[int] = None
    end_ns: Optional[int] = None
    wall_time_basis: str = "first to last timestamped record"
    source_sha256: Tuple[str, ...] = ()
    sub_agent_files: int = 0
    excluded: dict = field(default_factory=dict)
    notes: list = field(default_factory=list)

    @property
    def wall_time_ms(self) -> Optional[float]:
        if self.start_ns is None or self.end_ns is None:
            return None
        return (self.end_ns - self.start_ns) / 1_000_000

    def totals(self) -> dict:
        """Sums per counter kind over calls that report it, plus how many calls do not."""
        out = {}
        for name in ("input_tokens", "cache_read_tokens", "cache_creation_tokens",
                     "output_tokens", "reasoning_tokens"):
            values = [getattr(c, name) for c in self.model_calls]
            known = [v for v in values if v is not None]
            out[name] = {"total": sum(known) if known else None,
                         "calls_missing": len(values) - len(known)}
        return out

    def missing_measurements(self) -> list:
        """Names of measurements the source did not contain, with how many calls lack them."""
        missing = []
        for name, info in self.totals().items():
            if info["calls_missing"]:
                missing.append(f"{name} ({info['calls_missing']} of {len(self.model_calls)} model calls)")
        if self.model_calls and not any(c.model for c in self.model_calls):
            missing.append("model name")
        unknown = sum(1 for t in self.tool_calls if t.is_error is None)
        if unknown:
            missing.append(f"tool outcome ({unknown} of {len(self.tool_calls)} tool calls)")
        if self.start_ns is None or self.end_ns is None:
            missing.append("wall time")
        if self.model_calls and all(c.attempt is None for c in self.model_calls):
            missing.append("model-call retries")
        return missing


_ISO = re.compile(
    r"(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2}):(\d{2})(?:\.(\d{1,9}))?(Z|[+-]\d{2}:?\d{2})?\Z")


def iso_to_ns(value) -> Optional[int]:
    """ISO-8601 text to Unix nanoseconds. Text without a zone is read as UTC. None when unparsable."""
    if not isinstance(value, str):
        return None
    m = _ISO.match(value.strip())
    if not m:
        return None
    year, month, day, hour, minute, second = (int(x) for x in m.groups()[:6])
    fraction = (m.group(7) or "").ljust(9, "0")
    zone = m.group(8)
    try:
        seconds = timegm((year, month, day, hour, minute, second, 0, 0, 0))
    except (ValueError, OverflowError):
        return None
    if zone and zone != "Z":
        sign = 1 if zone[0] == "+" else -1
        digits = zone[1:].replace(":", "")
        seconds -= sign * (int(digits[:2]) * 3600 + int(digits[2:4]) * 60)
    return seconds * 1_000_000_000 + int(fraction)


def clean_label(value, limit: int = 64) -> Optional[str]:
    """A short printable label (a version or a model name) safe to put in a message."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = "".join(ch for ch in value.strip() if ch.isprintable())
    return text[:limit] if text else None


def count(value) -> Optional[int]:
    """A non-negative integer counter, or None when absent or not a plain integer."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value
