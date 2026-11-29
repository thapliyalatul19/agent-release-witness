# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Where the tokens went: a one-sided summary of a folder of agent transcripts.

Counts only. No prompt, completion, tool argument or tool result text is read, and
none is printed. Each run is named by the first eight characters of its session id,
its project folder and its date.
"""

from __future__ import annotations

import hashlib
from array import array
from datetime import datetime, timezone
from typing import Any

from .model import InputError
from .scan import KIND_ADVISOR, KIND_MAIN, KIND_NAMES, KIND_SUB, NO_VALUE, RunRow, SideScan

BY_CHOICES = ("project", "model", "kind", "entrypoint")
RANK_CHOICES = ("auto", "cost", "tokens", "cache-write", "output", "calls", "wall-time")
# Thresholds behind the one-line reasons for the most expensive runs.
LONG_LIVED_HOURS = 24
LONG_CONTEXT_TOKENS = 200_000
FAN_OUT_SHARE = 0.30
MANY_CALLS = 300


def _quantile(values: list[int], fraction: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = (len(ordered) - 1) * fraction
    lo = int(index)
    hi = min(lo + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (index - lo)


def _spread(values: list[int]) -> dict[str, Any]:
    if not values:
        return {"n": 0, "p25": None, "median": None, "p75": None}
    return {"n": len(values), "p25": _quantile(values, 0.25), "median": _quantile(values, 0.5),
            "p75": _quantile(values, 0.75)}


def _alias(value: str, kind: str, show: bool) -> str:
    if show:
        clean = "".join(c for c in value if c.isprintable())
        return clean[:160] or kind
    return f"{kind}-{hashlib.sha256((kind + ':' + value).encode('utf-8')).hexdigest()[:12]}"


class _Group:
    def __init__(self) -> None:
        self.runs = 0
        self.calls = 0
        self.tool_calls: int | None = 0
        self.tool_errors: int | None = 0
        self.tokens = {"plain_input": 0, "cache_write": 0, "cache_read": 0, "output": 0}
        self.calls_without_usage = 0
        self.context = array("q")  # input-side tokens of each call that reports all three parts
        self.output = array("q")
        self.by_kind = {KIND_MAIN: 0, KIND_SUB: 0, KIND_ADVISOR: 0}  # all tokens, by kind of call
        self.start_total: list[int] = []
        self.start_plain: list[int] = []
        self.start_write: list[int] = []
        self.start_read: list[int] = []

    def add_start(self, numbers: tuple | None) -> None:
        if not numbers:
            return
        plain, write, read, _, total = numbers
        if total is not None:
            self.start_total.append(total)
        for target, value in ((self.start_plain, plain), (self.start_write, write), (self.start_read, read)):
            if value is not None:
                target.append(value)

    def add_call(self, row: RunRow, index: int) -> None:
        self.calls += 1
        parts = (row.in_plain[index], row.in_write[index], row.in_read[index], row.out[index])
        if NO_VALUE in parts:
            self.calls_without_usage += 1
        for name, value in zip(("plain_input", "cache_write", "cache_read", "output"), parts):
            if value != NO_VALUE:
                self.tokens[name] += value
        self.by_kind[row.kinds[index]] += sum(v for v in parts if v != NO_VALUE)
        ctx = row.call_context(index)
        if ctx is not None:
            self.context.append(ctx)
        if row.out[index] != NO_VALUE:
            self.output.append(row.out[index])

    def as_dict(self, label: str) -> dict[str, Any]:
        total = sum(self.tokens.values())
        all_kinds = sum(self.by_kind.values())
        return {"group": label, "runs": self.runs, "model_calls": self.calls, "tool_calls": self.tool_calls,
                "tool_errors": self.tool_errors, "tokens": {**self.tokens, "total": total},
                "tokens_by_kind_of_call": {KIND_NAMES[k]: v for k, v in self.by_kind.items()},
                "sub_agent_share_of_tokens": (self.by_kind[KIND_SUB] / all_kinds) if all_kinds else None,
                "calls_without_complete_usage": self.calls_without_usage,
                "tokens_per_call": {"input_side_median": _quantile(list(self.context), 0.5),
                                    "output_median": _quantile(list(self.output), 0.5)},
                "session_start": {"total": _spread(self.start_total), "plain_input": _spread(self.start_plain),
                                  "cache_write": _spread(self.start_write), "cache_read": _spread(self.start_read)}}


def _reason(row: RunRow) -> str:
    reasons = []
    wall = row.wall_ms
    note = "from first to last record"
    if row.insight is not None and row.insight.wall_active_ms is not None:
        wall, note = row.insight.wall_active_ms, "from first to last record, estate quiet time removed"
    if wall is not None and wall / 3_600_000 >= LONG_LIVED_HOURS:
        reasons.append(f"long-lived: {wall / 3_600_000:.1f} h {note}")
    ctx = [c for c in (row.call_context(i) for i in range(row.calls) if row.kinds[i] == KIND_MAIN) if c is not None]
    median = _quantile(ctx, 0.5)
    if median is not None and median >= LONG_CONTEXT_TOKENS:
        reasons.append(f"long context: median {median:,.0f} input-side tokens per main call")
    totals = [0, 0]
    for i in range(row.calls):
        value = sum(v for v in (row.in_plain[i], row.in_write[i], row.in_read[i], row.out[i]) if v != NO_VALUE)
        totals[0 if row.kinds[i] == KIND_SUB else 1] += value
    share = totals[0] / sum(totals) if sum(totals) else 0
    if share >= FAN_OUT_SHARE:
        reasons.append(f"fan-out: {share * 100:.0f}% of tokens are in {row.sub_agent_files} sub-agent file(s)")
    if not reasons and row.calls >= MANY_CALLS:
        reasons.append(f"many calls: {row.calls:,} model calls")
    return "; ".join(reasons) or "no single dominant factor"


def _run_total(row: RunRow) -> int:
    return sum(v for arr in (row.in_plain, row.in_write, row.in_read, row.out) for v in arr if v != NO_VALUE)


def _rank_key(row: RunRow, rank_by: str):
    if rank_by == "cost":
        cost = row.run.metrics.get("cost")
        return (cost is not None, cost if cost is not None else 0)
    if rank_by == "cache-write":
        return sum(v for v in row.in_write if v != NO_VALUE)
    if rank_by == "output":
        return sum(v for v in row.out if v != NO_VALUE)
    if rank_by == "calls":
        return row.calls
    if rank_by == "wall-time":
        if row.insight is not None and row.insight.wall_active_ms is not None:
            return row.insight.wall_active_ms  # estate quiet time removed
        return row.wall_ms or 0
    return _run_total(row)


def summarise(scan: SideScan, *, by: str = "project", top: int = 10, rank_by: str = "auto",
              show_labels: bool = True, priced: bool = False) -> dict[str, Any]:
    if by not in BY_CHOICES:
        raise InputError("--by must be one of: " + ", ".join(BY_CHOICES) + ".")
    if rank_by not in RANK_CHOICES:
        raise InputError("--rank-by must be one of: " + ", ".join(RANK_CHOICES) + ".")
    if top < 0:
        raise InputError("--top must not be negative.")
    effective_rank = ("cost" if priced else "tokens") if rank_by == "auto" else rank_by
    groups: dict[str, _Group] = {}

    def group(name: str) -> _Group:
        return groups.setdefault(name, _Group())

    overall = _Group()
    for row in scan.rows:
        touched: set[str] = set()
        overall.runs += 1
        overall.tool_calls += row.tool_calls
        overall.tool_errors += row.tool_errors
        overall.add_start(row.first)
        for index in range(row.calls):
            overall.add_call(row, index)
            if by == "model":
                name = row.models[index]
            elif by == "kind":
                name = KIND_NAMES[row.kinds[index]]
            else:
                name = row.project if by == "project" else row.entrypoint
            target = group(name)
            if name not in touched:
                touched.add(name)
                target.runs += 1
                if by in ("project", "entrypoint"):
                    target.tool_calls += row.tool_calls
                    target.tool_errors += row.tool_errors
                    target.add_start(row.first)
                elif by == "kind":
                    if name == "main":
                        target.tool_calls += row.tool_calls - row.tool_calls_sub
                        target.add_start(row.first)
                    elif name == "sub-agent":
                        target.tool_calls += row.tool_calls_sub
                        for start in row.sub_starts:
                            target.add_start(start)
                    else:
                        target.tool_calls += 0
                else:  # model: tool calls cannot be assigned to one model
                    target.tool_calls = None
                    target.tool_errors = None
            target.add_call(row, index)
        if by == "model":
            group(row.first_model).add_start(row.first)
    rows = [g.as_dict(_alias(name, by, show_labels)) for name, g in sorted(groups.items(), key=lambda kv: -sum(kv[1].tokens.values()))]
    ranked = sorted(scan.rows, key=lambda r: _rank_key(r, effective_rank), reverse=True)[:top]
    top_runs = []
    for row in ranked:
        day = datetime.fromtimestamp(row.start_ns / 1e9, timezone.utc).strftime("%Y-%m-%d") if row.start_ns else None
        cost = row.run.metrics.get("cost")
        top_runs.append({"session": row.session, "project": _alias(row.project, "project", show_labels), "date": day,
                         "entrypoint": _alias(row.entrypoint, "entrypoint", show_labels),
                         "model": _alias(row.model, "model", show_labels),
                         "model_calls": row.calls, "tool_calls": row.tool_calls, "wall_hours": (row.wall_ms / 3_600_000) if row.wall_ms is not None else None,
                         "tokens": _run_total(row), "cost": float(cost) if cost is not None else None,
                         "reason": _reason(row),
                         **({"active_hours": row.insight.wall_active_ms / 3_600_000}
                            if row.insight is not None and row.insight.wall_active_ms is not None else {})})
    report = {"tool": "agentcostwitness", "report": "summary", "by": by, "rank_by": effective_rank,
              "selection": scan.selection(),
              "overall": overall.as_dict("all selected runs"), "groups": rows, "top_runs": top_runs,
              "reason_rules": {"long_lived_hours": LONG_LIVED_HOURS, "long_context_tokens": LONG_CONTEXT_TOKENS,
                               "fan_out_share": FAN_OUT_SHARE, "many_calls": MANY_CALLS}}
    if scan.quiet is not None and scan.insight_options is not None:
        from .insights import build_report
        report["insights"] = build_report(scan, scan.insight_options, show_labels=show_labels, top=min(top, scan.insight_options.top) if top else 0)
    return report


def _tok(value: Any) -> str:
    if value is None:
        return "-"
    number = float(value)
    for limit, divisor, suffix in ((1e9, 1e9, "B"), (1e6, 1e6, "M"), (1e4, 1e3, "k")):
        if abs(number) >= limit:
            return f"{number / divisor:.1f}{suffix}"
    return f"{number:,.0f}"


def _table(headers: list[str], rows: list[list[str]]) -> list[str]:
    widths = [max(len(headers[i]), *(len(r[i]) for r in rows)) if rows else len(headers[i]) for i in range(len(headers))]
    lines = ["  ".join(h.ljust(widths[i]) if i == 0 else h.rjust(widths[i]) for i, h in enumerate(headers))]
    lines.append("  ".join("-" * w for w in widths))
    for r in rows:
        lines.append("  ".join(c.ljust(widths[i]) if i == 0 else c.rjust(widths[i]) for i, c in enumerate(r)).rstrip())
    return lines


def _selection_lines(selection: dict, label: str) -> list[str]:
    lines = []
    flt = selection.get("filters") or {}
    window = f"{flt.get('since', 'start')} to {flt.get('until', 'now')} UTC"
    extras = [f"{k}: {', '.join(v) if isinstance(v, list) else v}" for k, v in flt.items() if k not in ("since", "until")]
    lines.append(f"{label}: {selection['runs_kept']:,} run(s) from {selection['files_found']:,} file(s) found, "
                 f"{selection['files_opened']:,} opened; window {window}" + (f"; {'; '.join(extras)}" if extras else ""))
    sample = selection.get("sample")
    if sample:
        lines.append(f"{label}: SAMPLE of {sample['kept']:,} run(s) (asked {sample['requested']:,}, seed {sample['seed']}); "
                     f"{sample['examined_files']:,} of {sample['eligible_files']:,} eligible files were examined.")
    skipped = selection["skipped"]
    if skipped["no_model_call"]:
        lines.append(f"{label}: {skipped['no_model_call']:,} file(s) had no model call and were skipped.")
    if skipped["not_readable_transcript"]:
        lines.append(f"{label}: {skipped['not_readable_transcript']:,} file(s) were not readable agent transcripts and were skipped.")
    left = selection.get("left_out_by_filter") or {}
    if left:
        lines.append(f"{label}: left out by filters: " + ", ".join(f"{k.replace('_', ' ')} {v:,}" for k, v in left.items()) + ".")
    return lines


def render_summary(report: dict[str, Any], max_groups: int = 25) -> str:
    lines = ["AgentCostWitness summary | counts only, no prompt text", *_selection_lines(report["selection"], "Runs")]
    lines.append("Tokens: plain input, cache write, cache read and output are kept apart. Context per call = plain + cache write + cache read.")
    heads = ["Group", "Runs", "Calls", "Tools", "Plain in", "Cache wr", "Cache rd", "Output", "Ctx/call med",
             "Start med", "Start p25..p75", "Sub share"]

    def row_for(item: dict[str, Any]) -> list[str]:
        start = item["session_start"]["total"]
        share = item["sub_agent_share_of_tokens"]
        return [item["group"], f"{item['runs']:,}", f"{item['model_calls']:,}", _tok(item["tool_calls"]),
                _tok(item["tokens"]["plain_input"]), _tok(item["tokens"]["cache_write"]),
                _tok(item["tokens"]["cache_read"]), _tok(item["tokens"]["output"]),
                _tok(item["tokens_per_call"]["input_side_median"]), _tok(start["median"]),
                f"{_tok(start['p25'])}..{_tok(start['p75'])}" if start["n"] else "-",
                f"{share * 100:.0f}%" if share is not None else "-"]

    shown = report["groups"][:max_groups] if max_groups else report["groups"]
    hidden = report["groups"][len(shown):]
    lines += ["", f"By {report['by']} (largest token total first)"]
    lines += _table(heads, [row_for(g) for g in shown] + [row_for(report["overall"])])
    if hidden:
        lines.append(f"and {len(hidden):,} more {report['by']} group(s) with {sum(g['runs'] for g in hidden):,} run(s) and "
                     f"{_tok(sum(g['tokens']['total'] for g in hidden))} tokens; all are in --json, or raise --max-groups.")
    start = report["overall"]["session_start"]
    if start["total"]["n"]:
        lines.append("")
        lines.append("Session start, first model call of each run (median, quartiles): " + "; ".join(
            f"{name} {_tok(start[key]['median'])} [{_tok(start[key]['p25'])}..{_tok(start[key]['p75'])}]"
            for name, key in (("total", "total"), ("plain input", "plain_input"), ("cache write", "cache_write"),
                              ("cache read", "cache_read"))))
    if report["top_runs"]:
        rule = report["reason_rules"]
        lines += ["", f"Top {len(report['top_runs'])} runs by {report['rank_by']} "
                      f"(reasons: long-lived >= {rule['long_lived_hours']} h, long context >= {rule['long_context_tokens']:,} tokens, "
                      f"fan-out >= {rule['fan_out_share'] * 100:.0f}% of tokens in sub-agents)"]
        with_active = any(t.get("active_hours") is not None for t in report["top_runs"])

        def hours(t: dict) -> str:
            if t["wall_hours"] is None:
                return "-"
            if with_active and t.get("active_hours") is not None:
                return f"{t['wall_hours']:.1f} ({t['active_hours']:.1f} active)"
            return f"{t['wall_hours']:.1f}"

        table = [[t["session"] or "-", t["date"] or "-", t["project"][:28], f"{t['model_calls']:,}", _tok(t["tokens"]),
                  hours(t), t["reason"]] for t in report["top_runs"]]
        lines += _table(["Session", "Date", "Project", "Calls", "Tokens", "Hours", "Why"], table)
    if report.get("insights"):
        from .insights import render_insights
        lines += render_insights(report["insights"])
    return "\n".join(lines) + "\n"
