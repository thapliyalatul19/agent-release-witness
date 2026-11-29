# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Stream a folder of agent transcripts one file at a time.

Each transcript is read, measured by the same code that measures an OTLP export
(``to_otlp`` then ``measure``), reduced to a small :class:`RunRow`, and dropped.
Only the rows stay in memory, so a few thousand sessions are read in minutes
without holding the sessions themselves.

Nothing here reads prompt text. The only fields taken from a transcript besides
the reader's own counters are the ``entrypoint`` marker, the folder name that
holds the file and the first timestamp.
"""

from __future__ import annotations

import random
import re
import sys
from array import array
from calendar import timegm
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import localcontext
from pathlib import Path
from typing import Iterable, Sequence

from agent_release_witness.traces import (TRANSCRIPT_FORMATS, ModelCall, RunRecord, TraceFormatError, detect_format,
                                          iter_trace_files, read_run_file, resolve_format, to_otlp)
from agent_release_witness.traces.session_facts import extract_session_facts, scan_activity, session_files

from .config import PriceBook
from .insight_options import InsightOptions
from .ingest import DEFAULT_TASK_ID, _decode_document
from .measure import measure
from .model import Dataset, InputError, Run
from .quiet import QuietTime

# A side is judged unable to speak for itself when more than this share of the
# transcript files that were opened held no model call or could not be read.
MAX_UNUSABLE_SHARE = 0.5
HEAD_BYTES = 256 * 1024
_ENTRYPOINT = re.compile(rb'"entrypoint"\s*:\s*"([A-Za-z0-9_.-]{1,40})"')
_FIRST_TS = re.compile(rb'"timestamp"\s*:\s*"([0-9T:.\-+Zz ]{19,40})"')
# The reader's accounting label for sources whose input counter already contains the cache counters
# (Codex). Written out here because the reader package does not export it.
INPUT_INCLUDES_CACHE = "input_includes_cache"
_STAMP = re.compile(r"(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2}):(\d{2})(?:\.(\d{1,9}))?(Z|[+-]\d{2}:?\d{2})?\Z")
KIND_MAIN, KIND_SUB, KIND_ADVISOR = 0, 1, 2
KIND_NAMES = {KIND_MAIN: "main", KIND_SUB: "sub-agent", KIND_ADVISOR: "advisor"}
GROUP_KEYS = ("project", "model", "entrypoint", "subagents")
NO_VALUE = -1


def parse_day(text: str, what: str) -> date:
    try:
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
            raise ValueError
        return date.fromisoformat(text)
    except ValueError:
        raise InputError(f"{what} must be a UTC date such as 2026-11-05.") from None


def _day_start_ns(day: date) -> int:
    return int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp()) * 1_000_000_000


@dataclass(frozen=True)
class Filters:
    """Which runs a side keeps. Dates are inclusive UTC days of the run's first timestamp."""

    since: date | None = None
    until: date | None = None
    projects: tuple[str, ...] = ()
    models: tuple[str, ...] = ()
    entrypoints: tuple[str, ...] = ()
    min_calls: int | None = None
    max_calls: int | None = None
    sample: int | None = None
    seed: int = 0

    def __post_init__(self) -> None:
        if self.since and self.until and self.until < self.since:
            raise InputError("The end date is before the start date.")
        for low, high in ((self.min_calls, self.max_calls),):
            if low is not None and high is not None and high < low:
                raise InputError("The maximum model-call count is below the minimum.")
        if self.sample is not None and self.sample < 1:
            raise InputError("--sample must be a positive number of runs.")

    @property
    def since_ns(self) -> int | None:
        return _day_start_ns(self.since) if self.since else None

    @property
    def until_ns(self) -> int | None:
        return _day_start_ns(self.until + timedelta(days=1)) if self.until else None

    def describe(self) -> dict:
        out: dict = {}
        if self.since:
            out["since"] = self.since.isoformat()
        if self.until:
            out["until"] = self.until.isoformat()
        for name, value in (("projects", self.projects), ("models", self.models), ("entrypoints", self.entrypoints)):
            if value:
                out[name] = list(value)
        if self.min_calls is not None:
            out["min_model_calls"] = self.min_calls
        if self.max_calls is not None:
            out["max_model_calls"] = self.max_calls
        return out


@dataclass
class RunRow:
    """One run, reduced. ``run`` carries the measured metrics; the rest is for grouping and summaries."""

    run: Run
    session: str
    project: str
    entrypoint: str
    model: str
    start_ns: int | None
    end_ns: int | None
    first: tuple | None  # (plain input, cache write, cache read, output, total) of the first main call; None is unknown
    sub_starts: list = field(default_factory=list)  # the same five numbers for each sub-agent's first call
    in_plain: array = field(default_factory=lambda: array("q"))
    in_write: array = field(default_factory=lambda: array("q"))
    in_read: array = field(default_factory=lambda: array("q"))
    out: array = field(default_factory=lambda: array("q"))
    kinds: bytearray = field(default_factory=bytearray)
    models: list = field(default_factory=list)
    first_model: str = "unknown"
    tool_calls: int = 0
    tool_calls_sub: int = 0
    tool_errors: int = 0
    sub_agent_files: int = 0
    spans: int = 0
    sha256: tuple = ()
    facts: object = None  # SessionFacts, only when the scan was asked for insights
    insight: object = None  # RunAnalysis, set when the side is finished

    @property
    def calls(self) -> int:
        return len(self.kinds)

    @property
    def wall_ms(self) -> float | None:
        if self.start_ns is None or self.end_ns is None:
            return None
        return (self.end_ns - self.start_ns) / 1_000_000

    def call_context(self, index: int) -> int | None:
        """Input-side tokens of one call (plain + cache write + cache read), None when any part is unknown."""
        parts = (self.in_plain[index], self.in_write[index], self.in_read[index])
        return None if NO_VALUE in parts else sum(parts)

    def group(self, key: str) -> str:
        if key == "project":
            return self.project
        if key == "model":
            return self.model
        if key == "entrypoint":
            return self.entrypoint
        if key == "subagents":
            return "with sub-agents" if KIND_SUB in self.kinds else "main only"
        raise InputError("Unknown grouping key.")


@dataclass
class SideScan:
    """The rows of one side plus a plain account of everything that was left out."""

    rows: list = field(default_factory=list)
    files_found: int = 0
    skipped_before_range: int = 0
    skipped_by_prefilter: Counter = field(default_factory=Counter)  # date, project, entrypoint (not opened)
    files_read: int = 0
    no_model_call: int = 0
    unreadable: int = 0
    otlp_files: int = 0
    filtered: Counter = field(default_factory=Counter)  # runs read but outside date, model, model calls
    sample_info: dict | None = None
    filters: Filters = field(default_factory=Filters)
    fingerprints: list = field(default_factory=list)
    spans: int = 0
    quiet: QuietTime | None = None  # record times of every file read, when insights were asked for
    insight_options: InsightOptions | None = None
    insight_files: int = 0

    @property
    def unusable(self) -> int:
        return self.no_model_call + self.unreadable

    @property
    def unusable_share(self) -> float:
        return self.unusable / self.files_read if self.files_read else 0.0

    @property
    def too_many_unusable(self) -> bool:
        return self.files_read > 0 and self.unusable_share > MAX_UNUSABLE_SHARE

    def selection(self) -> dict:
        out = {"route": "agent-transcripts", "filters": self.filters.describe(),
               "files_found": self.files_found, "files_opened": self.files_read,
               "not_opened": {"before_start_date": self.skipped_before_range, **{k: v for k, v in sorted(self.skipped_by_prefilter.items())}},
               "skipped": {"no_model_call": self.no_model_call, "not_readable_transcript": self.unreadable},
               "left_out_by_filter": dict(sorted(self.filtered.items())),
               "unusable_share": round(self.unusable_share, 4),
               "unusable_threshold": MAX_UNUSABLE_SHARE,
               "runs_kept": len(self.rows), "sample": self.sample_info}
        return out

    def skip_lines(self, label: str) -> list[str]:
        lines = []
        if self.no_model_call:
            lines.append(f"{label}: {self.no_model_call:,} file(s) had no model call and were skipped.")
        if self.unreadable:
            lines.append(f"{label}: {self.unreadable:,} file(s) were not readable agent transcripts and were skipped.")
        return lines


def looks_like_transcripts(paths: Sequence[Path], input_format: str) -> bool:
    """True when the files on a side are agent transcripts (checked on a few spread-out files)."""
    try:
        wanted = resolve_format(input_format)
    except TraceFormatError as exc:
        raise InputError(str(exc)) from None
    if wanted == "otlp":
        return False
    if wanted is not None:
        return True
    try:
        files = iter_trace_files(paths)
    except TraceFormatError as exc:
        raise InputError(str(exc)) from None
    if not files:
        return False
    picks = {0, len(files) // 4, len(files) // 2, (3 * len(files)) // 4, len(files) - 1}
    return any(detect_format(files[i]).format in TRANSCRIPT_FORMATS for i in sorted(picks))


def _stamp_ns(text: str) -> int | None:
    """An ISO 8601 time as Unix nanoseconds (UTC when it has no zone), or None. Only used to skip files early."""
    m = _STAMP.match(text.strip())
    if not m:
        return None
    year, month, day, hour, minute, second = (int(x) for x in m.groups()[:6])
    try:
        seconds = timegm((year, month, day, hour, minute, second, 0, 0, 0))
    except (ValueError, OverflowError):
        return None
    zone = m.group(8)
    if zone and zone != "Z":
        digits = zone[1:].replace(":", "")
        offset = int(digits[:2]) * 3600 + int(digits[2:4]) * 60
        seconds -= offset if zone[0] == "+" else -offset
    return seconds * 1_000_000_000 + int((m.group(7) or "").ljust(9, "0"))


def _head(path: Path) -> tuple[int | None, str]:
    """First timestamp (UTC nanoseconds) and entry-point marker from the start of a file."""
    try:
        with path.open("rb") as stream:
            data = stream.read(HEAD_BYTES)
    except OSError:
        return None, "unknown"
    ts = _FIRST_TS.search(data)
    first = _stamp_ns(ts.group(1).decode("ascii", "replace")) if ts else None
    entry = _ENTRYPOINT.search(data)
    return first, entry.group(1).decode("ascii") if entry else "unknown"


def _text_match(value: str, needles: tuple[str, ...]) -> bool:
    low = value.lower()
    return any(n.lower() in low for n in needles)


def _plain_input(call: ModelCall) -> int | None:
    if call.input_tokens is None:
        return None
    if call.accounting != INPUT_INCLUDES_CACHE:
        return call.input_tokens
    if call.cache_read_tokens is None:
        return None
    return max(call.input_tokens - call.cache_read_tokens - (call.cache_creation_tokens or 0), 0)


def _numbers(call: ModelCall) -> tuple:
    """(plain input, cache write, cache read, output, input-side total); None marks an unknown part."""
    return (_plain_input(call), call.cache_creation_tokens, call.cache_read_tokens, call.output_tokens,
            call.total_input_tokens)


def _dominant(models: Iterable[str | None]) -> str:
    counts = Counter(m for m in models if m)
    if not counts:
        return "unknown"
    return sorted(counts.items(), key=lambda item: (-item[1], item[0]))[0][0]


def build_row(record: RunRecord, path: Path, *, task_id: str, prices: PriceBook | None,
              entrypoint: str | None = None) -> RunRow | None:
    """Measure one run with the OTLP code path and reduce it. None when it has no model call."""
    if not record.model_calls:
        return None
    document = to_otlp(record, task_id)
    spans = tuple(span for span, _ in _decode_document(document))
    with localcontext() as context:
        context.prec = 64
        measured = measure(Dataset(spans, tuple(record.source_sha256), 0), prices)
    if len(measured.runs) != 1:
        raise InputError("A transcript could not be assigned to one run.")
    run = measured.runs[0]
    calls = list(record.model_calls)
    order = sorted(range(len(calls)), key=lambda i: (calls[i].start_ns is None, calls[i].start_ns or 0, i))
    row = RunRow(run=run, session=(record.session_id or "")[:8], project="(none)", entrypoint=entrypoint or "unknown",
                 model=_dominant(c.model for c in calls), start_ns=record.start_ns, end_ns=record.end_ns, first=None,
                 tool_calls=len(record.tool_calls), tool_calls_sub=sum(1 for t in record.tool_calls if t.sidechain),
                 tool_errors=sum(1 for t in record.tool_calls if t.is_error),
                 sub_agent_files=record.sub_agent_files, spans=len(spans), sha256=tuple(record.source_sha256))
    seen_agents: set = set()
    for index in order:
        call = calls[index]
        numbers = _numbers(call)
        plain, write, read, out = numbers[:4]
        row.in_plain.append(NO_VALUE if plain is None else plain)
        row.in_write.append(NO_VALUE if write is None else write)
        row.in_read.append(NO_VALUE if read is None else read)
        row.out.append(NO_VALUE if out is None else out)
        kind = KIND_ADVISOR if call.kind == "advisor" else KIND_SUB if call.sidechain else KIND_MAIN
        row.kinds.append(kind)
        row.models.append(sys.intern(call.model or "unknown"))
        if kind == KIND_MAIN and row.first is None:
            row.first = numbers
            row.first_model = call.model or "unknown"
        elif kind == KIND_SUB:
            agent = call.agent_id or "?"
            if agent not in seen_agents:
                seen_agents.add(agent)
                row.sub_starts.append(numbers)
    if row.first is None and calls:
        # No main-thread call (only sidechain records): the earliest call is the start.
        row.first = _numbers(calls[order[0]])
        row.first_model = calls[order[0]].model or "unknown"
    _set_start_metrics(run, row.first)
    run.group = {key: row.group(key) for key in GROUP_KEYS}
    return row


def _set_start_metrics(run: Run, first: tuple | None) -> None:
    plain, write, read, _, total = first if first else (None,) * 5
    run.metrics["first_call_input"] = plain
    run.metrics["first_call_cache_write"] = write
    run.metrics["first_call_cache_read"] = read
    run.metrics["first_call_tokens"] = total


def scan_side(paths: Sequence[Path], *, filters: Filters, input_format: str = "auto",
              task_id: str | None = None, prices: PriceBook | None = None,
              on_progress=None, insights: InsightOptions | None = None) -> SideScan:
    """Read, measure and reduce every selected transcript. One file in memory at a time.

    With ``insights`` each kept Claude Code session is read a second time, line by line, for the facts the
    cost insights need (cache lifetimes, compaction, tool-result sizes, waits), and every record time of every
    file that was opened goes to the quiet-time map.
    """
    scan = SideScan(filters=filters)
    if insights is not None:
        scan.insight_options = insights
        scan.quiet = QuietTime(insights.quiet_gap_minutes)
    try:
        files = iter_trace_files(paths)
    except TraceFormatError as exc:
        raise InputError(str(exc)) from None
    if not files:
        raise InputError("A trace input directory contains no JSON trace files.")
    scan.files_found = len(files)
    since_ns, until_ns = filters.since_ns, filters.until_ns
    need_head = bool(filters.entrypoints) or until_ns is not None
    eligible: list[Path] = []
    heads: dict[Path, tuple[int | None, str]] = {}
    for path in files:
        if since_ns is not None:
            try:
                if path.stat().st_mtime_ns < since_ns:
                    scan.skipped_before_range += 1
                    continue
            except OSError:
                scan.unreadable += 1
                continue
        if filters.projects and not _text_match(path.parent.name, filters.projects):
            scan.skipped_by_prefilter["project"] += 1
            continue
        if need_head:
            first, entry = _head(path)
            if until_ns is not None and first is not None and first >= until_ns:
                scan.skipped_by_prefilter["after_end_date"] += 1
                continue
            if filters.entrypoints and entry.lower() not in {e.lower() for e in filters.entrypoints}:
                scan.skipped_by_prefilter["entrypoint"] += 1
                continue
            heads[path] = (first, entry)
        eligible.append(path)
    eligible_count = len(eligible)
    if filters.sample is not None:
        random.Random(filters.seed).shuffle(eligible)
    forced = input_format if input_format != "auto" else None
    examined = 0
    for path in eligible:
        if filters.sample is not None and len(scan.rows) >= filters.sample:
            break
        examined += 1
        if on_progress and examined % 500 == 0:
            on_progress(examined, eligible_count)
        scan.files_read += 1
        try:
            records = read_run_file(path, format=forced)
        except TraceFormatError:
            scan.unreadable += 1
            if detect_format(path).format == "otlp":
                scan.otlp_files += 1
            continue
        kept_file = False
        for record in records:
            if not record.model_calls:
                scan.no_model_call += 1
                continue
            if since_ns is not None and (record.start_ns is None or record.start_ns < since_ns):
                scan.filtered["before_start_date"] += 1
                continue
            if until_ns is not None and record.start_ns is not None and record.start_ns >= until_ns:
                scan.filtered["after_end_date"] += 1
                continue
            if filters.min_calls is not None and len(record.model_calls) < filters.min_calls:
                scan.filtered["model_calls_below_minimum"] += 1
                continue
            if filters.max_calls is not None and len(record.model_calls) > filters.max_calls:
                scan.filtered["model_calls_above_maximum"] += 1
                continue
            if filters.models and not _text_match(_dominant(c.model for c in record.model_calls), filters.models):
                scan.filtered["model"] += 1
                continue
            entry = heads[path][1] if path in heads else _head(path)[1]
            if filters.entrypoints and entry.lower() not in {e.lower() for e in filters.entrypoints}:
                scan.filtered["entrypoint"] += 1
                continue
            row = build_row(record, path, task_id=task_id or DEFAULT_TASK_ID, prices=prices, entrypoint=entry)
            if row is None:
                scan.no_model_call += 1
                continue
            if record.format == "claude-code-session":
                row.project = path.parent.name or "(none)"
                row.run.group["project"] = row.project
            scan.fingerprints.extend(record.source_sha256)
            scan.spans += row.spans
            scan.rows.append(row)
            if scan.quiet is not None and record.format == "claude-code-session":
                kept_file = True
                row.facts = extract_session_facts(path, min_wait_s=insights.wait_threshold_s, on_activity=scan.quiet.add)
                scan.insight_files += 1
        if scan.quiet is not None and not kept_file and all(r.format == "claude-code-session" for r in records):
            # Read but not kept: its record times still tell when the machine was in use.
            for member in session_files(path):
                scan_activity(member, scan.quiet.add)
    if scan.otlp_files:
        raise InputError("This side mixes agent transcripts with OTLP or Console trace exports. "
                         "Read them separately: a side is either one or the other.")
    if filters.sample is not None:
        scan.sample_info = {"requested": filters.sample, "seed": filters.seed, "eligible_files": eligible_count,
                            "examined_files": examined, "kept": len(scan.rows),
                            "complete": len(scan.rows) >= filters.sample}
    scan.fingerprints = sorted(set(scan.fingerprints))
    if insights is not None:
        from .insights import finalize
        finalize(scan, insights)
    return scan
