# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Local, payload-free terminal and HTML views of a comparison result.

Render only the documented report fields. No trace payloads, paths, or arbitrary
objects are serialized into either view. The HTML has no scripts or remote assets.
"""

from __future__ import annotations

import html
import math
import re
import unicodedata
from decimal import Decimal
from typing import Any

from .model import ALL_METRICS, METRICS

_LABELS = {
    "input_tokens": "Input tokens",
    "output_tokens": "Output tokens",
    "cached_tokens": "Cache-read tokens",
    "cache_write_tokens": "Cache-write tokens",
    "model_calls": "Model calls",
    "tool_calls": "Tool calls",
    "retries": "Explicit retries",
    "wall_time_ms": "Wall time (ms)",
    "cost": "Text-token cost",
    "input_tokens_per_call": "Input tokens / model call",
    "cache_hit_ratio": "Cache-read ratio",
    "max_tool_repetitions": "Maximum same-tool calls",
    "first_call_tokens": "Session start: first-call input-side tokens",
    "first_call_input": "Session start: plain input",
    "first_call_cache_write": "Session start: cache write",
    "first_call_cache_read": "Session start: cache read",
    "peak_context_tokens": "Peak context of the main thread (tokens)",
    "cache_read_above_threshold": "Cache-read tokens on calls above the context threshold",
    "cache_write_long_tokens": "Cache-write tokens at the long lifetime",
    "cache_write_unread_tokens": "Cache-write tokens not read again",
    "cache_rewrite_tokens": "Mid-session cache-rewrite tokens",
    "sub_agent_input_tokens": "Sub-agent input-side tokens",
    "tool_result_chars": "Tool-result characters",
    "tool_wait_ms": "Tool-wait time, quiet time removed (ms)",
    "active_wall_time_ms": "Wall time, quiet time removed (ms)",
}
_TITLES = {
    "NO_MATCHED_TASKS": "No matched tasks",
    "UNMATCHED_TASK": "Task missing from one cohort",
    "INSUFFICIENT_SAMPLES": "Insufficient repetitions",
    "DATA_INCOMPLETE": "Incomplete measurement",
    "SHARED_RUN_IDS": "Run identifiers reused",
    "BUDGET_EXCEEDED": "Budget exceeded",
    "MORE_MODEL_CALLS": "More model calls",
    "LONGER_PROMPTS": "More input per model call",
    "MORE_OUTPUT_TOKENS": "More output tokens",
    "CACHE_HIT_LOSS": "Lower cache-read ratio",
    "MORE_RETRIES": "More explicit retries",
    "MODEL_SWAP": "Model composition changed",
    "TOOL_REPETITION": "More repeated tool calls",
    "MIX_SHIFT": "Change explained by a shift in the mix of runs",
}
_SAMPLE_LABELS = {
    "single_sample": "Single sample",
    "insufficient": "Insufficient repetitions",
    "repeated": "Repeated samples",
    "unmatched": "Unmatched",
}
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")


def _plain(value: Any) -> str:
    """Remove terminal controls and invisible direction overrides from labels."""
    text = _ANSI.sub("", str(value))
    return "".join(
        c if unicodedata.category(c) not in {"Cc", "Cf", "Cs", "Zl", "Zp"}
        else " " for c in text
    )


def _h(value: Any) -> str:
    return html.escape(_plain(value), quote=True)


def _numeric(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return None
    try:
        result = float(value)
    except (ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def _format(value: Any, metric: str = "", currency: str = "") -> str:
    number = _numeric(value)
    if number is None:
        return "unknown"
    if metric == "cost":
        if number != 0 and abs(number) < 0.000001:
            amount = f"{number:.3g}"
        else:
            amount = f"{number:,.6f}"
        return f"{_plain(currency)} {amount}".strip()
    if metric == "cache_hit_ratio":
        return f"{number * 100:,.2f}%"
    return f"{number:,.2f}".rstrip("0").rstrip(".") if number % 1 else f"{number:,.0f}"


def _change(comparison: dict[str, Any]) -> str:
    if comparison.get("change_kind") == "from_zero":
        return "from zero"
    value = _numeric(comparison.get("change_pct"))
    return "unknown" if value is None else f"{value:+.1f}%"


def _currency(result: dict[str, Any]) -> str:
    return _plain((result.get("prices") or {}).get("currency", ""))


def _summary(task: dict[str, Any], metric: str, side: str) -> dict[str, Any]:
    return (task.get("metrics", {}).get(metric, {}).get(side) or {})


def _metric_names(task: dict[str, Any]) -> list[str]:
    """The documented metrics, plus the session-start ones when any run has them."""
    present = task.get("metrics", {})
    names = list(METRICS)
    for metric in ALL_METRICS[len(METRICS):]:
        record = present.get(metric)
        if record and any(record.get(side, {}).get("n") for side in ("baseline", "candidate")):
            names.append(metric)
    return names


def _selection_lines(result: dict[str, Any]) -> list[str]:
    """What was read and what was left out, once per side. Counts only."""
    lines = []
    for side, info in (result.get("selection") or {}).items():
        flt = info.get("filters") or {}
        window = ""
        if flt.get("since") or flt.get("until"):
            window = f"; window {flt.get('since', 'start')} to {flt.get('until', 'now')} UTC"
        extras = [f"{k} {', '.join(v) if isinstance(v, list) else v}" for k, v in flt.items() if k not in ("since", "until")]
        lines.append(f"{side}: {info.get('runs_kept', 0):,} run(s) from {info.get('files_found', 0):,} file(s), "
                     f"{info.get('files_opened', 0):,} opened{window}" + (f"; {'; '.join(extras)}" if extras else ""))
        sample = info.get("sample")
        if sample:
            lines.append(f"{side}: SAMPLE of {sample.get('kept', 0):,} run(s) (asked {sample.get('requested', 0):,}, seed {sample.get('seed', 0)}); "
                         f"{sample.get('examined_files', 0):,} of {sample.get('eligible_files', 0):,} eligible files were examined.")
        skipped = info.get("skipped") or {}
        if skipped.get("no_model_call"):
            lines.append(f"{side}: {skipped['no_model_call']:,} file(s) had no model call and were skipped.")
        if skipped.get("not_readable_transcript"):
            lines.append(f"{side}: {skipped['not_readable_transcript']:,} file(s) were not readable agent transcripts and were skipped.")
        left = info.get("left_out_by_filter") or {}
        if left:
            lines.append(f"{side}: left out by filters: " + ", ".join(f"{k.replace('_', ' ')} {v:,}" for k, v in left.items()) + ".")
    return lines


def _share(value: Any) -> str:
    number = _numeric(value)
    return "-" if number is None else f"{number * 100:.0f}%"


def _mix_lines(task: dict[str, Any]) -> list[str]:
    """Within-group comparisons for every metric and key whose mix of runs moved."""
    lines = []
    for item in task.get("mix_shift", []):
        overall = item.get("overall", {})
        adjusted = _numeric(item.get("mix_adjusted_change_pct"))
        verdict = {"mostly_explained_by_mix": "MOSTLY EXPLAINED BY THE MIX",
                   "within_group_change_reported": "mix moved; within-group change reported",
                   "too_few_runs_per_group": "mix moved; too few runs per group to adjust"}.get(item.get("status"), item.get("status", ""))
        lines.append(f"Mix by {_plain(item.get('key'))} for {_plain(item.get('metric'))}: overall {_change({'change_pct': overall.get('change_pct'), 'change_kind': 'relative'})}"
                     + (f", within the same {_plain(item.get('key'))} {adjusted:+.1f}%" if adjusted is not None else "") + f" | {verdict}")
        rows = [[_plain(g.get("group")), f"{g.get('baseline_runs', 0)}/{g.get('candidate_runs', 0)}",
                 f"{_share(g.get('baseline_share'))} -> {_share(g.get('candidate_share'))}",
                 f"{_format(g.get('baseline_median'), item.get('metric', ''))} -> {_format(g.get('candidate_median'), item.get('metric', ''))}",
                 _change({"change_pct": g.get("change_pct"), "change_kind": "relative"}) if g.get("change_pct") is not None else "n/a"]
                for g in item.get("groups", [])]
        if rows:
            lines.extend("  " + line for line in _terminal_table(["Group", "Runs b/c", "Share", "Median", "Change"], rows))
        other = item.get("other_groups")
        if other:
            lines.append(f"  and {other.get('groups', 0)} other group(s) with too few runs on one side to compare "
                         f"({other.get('baseline_runs', 0)} baseline / {other.get('candidate_runs', 0)} candidate runs)")
    return lines


def _finding_lines(findings: list[dict[str, Any]]) -> list[str]:
    """One terminal line per distinct finding. Findings that differ only by side are merged and named."""
    order: list[tuple] = []
    merged: dict[tuple, dict[str, Any]] = {}
    for finding in findings:
        evidence = finding.get("evidence") or {}
        reason = evidence.get("reason") if isinstance(evidence, dict) else None
        key = (finding.get("severity"), finding.get("code"), finding.get("task"), finding.get("message"),
               finding.get("metric"), reason, finding.get("baseline") if reason is None else None,
               finding.get("candidate") if reason is None else None,
               evidence.get("key") if isinstance(evidence, dict) and finding.get("code") == "MIX_SHIFT" else None)
        if key not in merged:
            merged[key] = {"finding": finding, "sides": [], "runs": 0, "count": 0}
            order.append(key)
        entry = merged[key]
        entry["count"] += 1
        if isinstance(evidence, dict):
            if evidence.get("side") and evidence["side"] not in entry["sides"]:
                entry["sides"].append(evidence["side"])
            if isinstance(evidence.get("runs_affected"), int):
                entry["runs"] += evidence["runs_affected"]
    lines = []
    for key in order:
        entry = merged[key]
        finding = entry["finding"]
        task = _plain(finding.get("task") or "comparison")
        severity = _plain(finding.get("severity", "info")).upper()
        evidence = finding.get("evidence") or {}
        details = []
        if isinstance(evidence, dict) and evidence.get("reason"):
            details.append(f"reason: {_plain(evidence['reason'])}")
            if finding.get("metric"):
                details.append(f"metric: {_plain(finding['metric'])}")
            if entry["sides"]:
                details.append("side: " + " and ".join(_plain(x) for x in entry["sides"]))
            if entry["runs"]:
                details.append(f"{entry['runs']:,} run(s)")
        suffix = f" ({'; '.join(details)})" if details else ""
        lines.append(f"  {severity} {_plain(finding.get('code', ''))} [{task}] {_plain(finding.get('message', ''))}{suffix}")
    return lines


def _sample_label(task: dict[str, Any]) -> str:
    return _SAMPLE_LABELS.get(task.get("sample_quality"), "Evidence unavailable")


def _evidence_label(task: dict[str, Any], findings: list[dict[str, Any]]) -> str:
    related = [f for f in findings if f.get("task") == task.get("task")]
    if any(f.get("blocking") for f in related):
        return "Over budget"
    if any(f.get("inconclusive") for f in related):
        return "Inconclusive"
    return _sample_label(task)


def _terminal_stats(stats: dict[str, Any], metric: str, currency: str) -> str:
    median = _format(stats.get("median"), metric, currency)
    if stats.get("median") is None:
        return f"unknown (known={stats.get('n', 0)}, missing={stats.get('missing', 0)})"
    bounds = f"{_format(stats.get('min'), metric)}..{_format(stats.get('max'), metric)}"
    partial = f"; missing={stats['missing']}" if stats.get("missing") else ""
    return f"{median} [{bounds}]{partial}"


def _terminal_table(headers: list[str], rows: list[list[str]]) -> list[str]:
    widths = [len(header) for header in headers]
    for row in rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))
    lines = ["  ".join(cell.ljust(widths[i]) for i, cell in enumerate(headers)).rstrip()]
    lines.append("  ".join("-" * width for width in widths))
    lines.extend("  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)).rstrip() for row in rows)
    return lines


def render_terminal(result: dict[str, Any]) -> str:
    """Render the actual measured values; no pooled average or inferred cost."""
    summary = result.get("summary", {})
    findings = result.get("findings", [])
    currency = _currency(result)
    lines = [
        f"AgentCostWitness {_plain(result.get('tool_version', '0.1.0'))} | "
        f"{_plain(result.get('verdict', 'INCONCLUSIVE'))} | exit {_plain(result.get('exit_code', 2))}",
        f"Matched tasks: {summary.get('matched_tasks', 0)} | "
        f"Unmatched baseline/candidate: {summary.get('unmatched_baseline', 0)}/{summary.get('unmatched_candidate', 0)} | "
        f"Runs baseline/candidate: {summary.get('baseline_runs', 0)}/{summary.get('candidate_runs', 0)}",
    ]
    prices = result.get("prices")
    lines.append(
        f"Prices: {_plain(prices.get('as_of', 'undated'))} {currency}; same price file on both sides."
        if prices else "Prices: none supplied; unknown cost stays unknown."
    )
    lines.append("Values: median [observed min..max]. Repeated samples describe spread, not statistical significance.")
    lines.extend(_selection_lines(result))
    for task in result.get("tasks", []):
        lines.extend(["", f"Task: {_plain(task.get('task', 'unknown'))} | "
                      f"{_plain(task.get('status', 'unknown'))} | {_sample_label(task)} | "
                      f"runs {task.get('baseline_samples', 0)}/{task.get('candidate_samples', 0)}"])
        rows = []
        for metric in _metric_names(task):
            comparison = task.get("metrics", {}).get(metric, {})
            rows.append([
                _LABELS[metric],
                _terminal_stats(_summary(task, metric, "baseline"), metric, currency),
                _terminal_stats(_summary(task, metric, "candidate"), metric, currency),
                _change(comparison) if task.get("status") == "matched" else "unmatched",
            ])
        lines.extend(_terminal_table(["Metric", "Baseline", "Candidate", "Change"], rows))
        lines.extend(_mix_lines(task))
        for group in ("models", "tools"):
            values = task.get(group, {})
            baseline = ", ".join(_plain(x) for x in values.get("baseline", [])) or "none observed"
            candidate = ", ".join(_plain(x) for x in values.get("candidate", [])) or "none observed"
            lines.append(f"{group.capitalize()}: {baseline} -> {candidate}")
    lines.extend(["", "Findings:"])
    if not findings:
        lines.append("  No budget violations or evidence gaps were identified under the configured policy.")
    for text in _finding_lines(findings):
        lines.append(text)
    lines.append("Signals can overlap; they do not allocate causal dollar contributions. Budgets apply to exported observations.")
    return "\n".join(_plain(line) for line in lines) + "\n"


_CSS = """
:root{color-scheme:light;--ink:#14233b;--muted:#5c6b7d;--line:#dfe5ee;--paper:#fff;--bg:#f3f5f9;--blue:#4675bc;--teal:#127c71;--amber:#a64a13;--red:#b83a3a}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.55 ui-sans-serif,system-ui,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}
a{color:inherit}main{max-width:1240px;margin:auto;padding:0 34px 56px}.masthead{background:#14233b;color:#fff;padding:28px 0 34px}.masthead-inner{max-width:1240px;padding:0 34px;margin:auto}.brand{font-size:13px;letter-spacing:.075em;font-weight:750;display:flex;align-items:center;gap:12px}.mark{width:32px;height:32px;display:grid;place-items:center;border:1px solid #69809b;border-radius:8px;font-size:12px;letter-spacing:0}.brand small{margin-left:auto;color:#c2cddd;font-size:11px;font-weight:500;letter-spacing:.04em}.hero{display:flex;justify-content:space-between;gap:32px;align-items:flex-end;margin-top:30px}.eyebrow{margin:0 0 8px;text-transform:uppercase;letter-spacing:.13em;font-size:11px;font-weight:750;color:#a7bdd8}h1{font-size:34px;line-height:1.15;margin:0 0 10px;letter-spacing:-.035em;font-weight:700}.subtitle{margin:0;max-width:680px;color:#c5d1e1;font-size:14px}.verdict{text-align:right;white-space:nowrap}.verdict strong{display:block;font-size:25px;line-height:1.3}.verdict small{color:#c5d1e1;font-size:12px}.dot{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:9px;background:currentColor}.verdict.pass{color:#8ee0c6}.verdict.fail{color:#ffc18c}.verdict.unknown{color:#f1d78d}
.overview{display:grid;grid-template-columns:repeat(4,1fr);gap:14px;margin:24px 0}.stat{background:var(--paper);border:1px solid var(--line);border-radius:10px;padding:16px 18px}.stat-label{display:block;text-transform:uppercase;font-size:10px;letter-spacing:.1em;font-weight:750;color:var(--muted)}.stat strong{display:block;font-size:26px;margin:3px 0;letter-spacing:-.025em}.stat small{font-size:12px;color:var(--muted)}.section-heading{display:flex;justify-content:space-between;align-items:baseline;gap:16px;margin:30px 0 12px}h2{font-size:20px;margin:0;letter-spacing:-.02em}.section-heading p{font-size:12px;margin:0;color:var(--muted)}.panel{background:var(--paper);border:1px solid var(--line);border-radius:11px;overflow:hidden}.table-scroll{overflow-x:auto}table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}th,td{text-align:left;vertical-align:top;padding:13px 16px;border-bottom:1px solid var(--line)}thead th{font-size:10px;letter-spacing:.065em;text-transform:uppercase;color:var(--muted);background:#f8f9fc;font-weight:750;white-space:nowrap}tbody tr:last-child td,tbody tr:last-child th{border-bottom:0}tbody th{font-weight:600}.task-name{max-width:270px;overflow-wrap:anywhere}.task-name strong{font-size:13px;display:block}.sub{display:block;color:var(--muted);font-size:11px;margin-top:3px;font-weight:400}.number{font-weight:650;font-size:13px;white-space:nowrap}.delta{font-size:13px;font-weight:750;white-space:nowrap}.increase{color:var(--amber)}.decrease{color:var(--teal)}.neutral{color:var(--muted)}.badge{display:inline-block;font-size:10px;font-weight:700;padding:3px 8px;border-radius:5px;background:#edf2f7;color:#51617b;white-space:nowrap}.badge.fail{background:#fff0e1;color:#9c4210}.badge.pass{background:#e6f4ed;color:#1b6d51}.badge.unknown{background:#fff6df;color:#82611a}.cost-bar{display:block;width:100%;min-width:90px;height:4px;background:#edf1f6;margin-top:9px;border-radius:4px;overflow:hidden}.cost-bar i{display:block;height:100%;background:var(--blue);border-radius:4px}.cost-bar.candidate i{background:var(--teal)}.cost-bar.candidate.higher i{background:#cc7947}.note{padding:12px 16px;color:var(--muted);font-size:12px;background:#f8f9fc;border-top:1px solid var(--line);margin:0}.empty{padding:24px;color:var(--muted);margin:0}.notice{border-left:3px solid #e5b15e;background:#fff9eb;border-radius:0 7px 7px 0;padding:12px 16px;font-size:13px;margin:20px 0}.notice strong{display:block;margin-bottom:3px}
.task-detail{margin-top:18px;background:var(--paper);border:1px solid var(--line);border-radius:11px;overflow:hidden;break-inside:avoid}.task-header{padding:20px 20px 14px;display:flex;justify-content:space-between;align-items:flex-start;gap:18px}.task-header h3{margin:0;font-size:17px;letter-spacing:-.015em;overflow-wrap:anywhere}.task-header p{margin:5px 0 0;font-size:12px;color:var(--muted)}.metrics tbody th{font-size:12px;width:25%;white-space:nowrap}.metrics td{font-size:12px}.metrics .emphasis{background:#f5f8fc}.metric-value{font-weight:650;display:block;white-space:nowrap}.metric-spread{font-size:10px;color:var(--muted);display:block;line-height:1.65;white-space:nowrap}.overlap{display:block;color:var(--muted);font-size:10px;margin-top:3px;font-weight:400}.task-footer{padding:13px 20px;border-top:1px solid var(--line);color:var(--muted);font-size:11px;overflow-wrap:anywhere}.task-footer p{margin:3px 0}.findings{list-style:none;margin:0;padding:0}.finding{padding:15px 18px;border-bottom:1px solid var(--line);display:grid;grid-template-columns:24px 1fr;gap:9px}.finding:last-child{border-bottom:0}.finding-icon{width:20px;height:20px;border-radius:50%;display:grid;place-items:center;background:#eaf0f8;color:#456a9c;font-size:12px;font-weight:750;margin-top:1px}.finding.error .finding-icon{background:#ffebdc;color:#a54b13}.finding.warning .finding-icon{background:#fff4d6;color:#8b681b}.finding h4{font-size:12px;margin:0 0 4px;font-weight:750}.finding p{font-size:12px;margin:0;color:var(--muted);overflow-wrap:anywhere}.finding .code{font-family:ui-monospace,SFMono-Regular,Consolas,monospace;font-size:10px;color:var(--muted);display:block;margin-top:6px}.finding-scope{font-weight:400;color:var(--muted)}.task-findings{border-top:1px solid var(--line)}.task-findings .finding{padding:13px 20px}.provenance{display:grid;grid-template-columns:1fr 1fr;gap:18px;margin-top:28px}.provenance section{padding:18px 20px}.provenance h2{font-size:14px}.provenance p,.provenance li{font-size:12px;color:var(--muted);margin:8px 0}.provenance ul{padding-left:18px;margin:10px 0}.hash{font-family:ui-monospace,SFMono-Regular,Consolas,monospace;font-size:10px;overflow-wrap:anywhere}.footer{margin-top:26px;color:var(--muted);font-size:11px;line-height:1.7}.footer strong{color:var(--ink)}.sr-only{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip:rect(0,0,0,0);white-space:nowrap;border:0}
@media(max-width:760px){main{padding:0 16px 34px}.masthead-inner{padding:0 16px}.masthead{padding:20px 0 25px}.hero{display:block;margin-top:24px}.verdict{text-align:left;margin-top:19px}.verdict strong{font-size:22px}h1{font-size:28px}.brand small{max-width:120px;text-align:right;font-size:10px}.overview{grid-template-columns:repeat(2,1fr);gap:9px;margin:16px 0}.stat{padding:12px 14px}.stat strong{font-size:22px}.section-heading{display:block}.section-heading p{margin-top:5px}.provenance{grid-template-columns:1fr;gap:12px}.task-header{padding:16px}.task-header h3{font-size:15px}.task-header .badge{white-space:normal;min-width:90px}th,td{padding:11px 13px}.metrics tbody th{min-width:160px}.task-footer{padding:13px 16px}}
@media print{body{background:#fff;font-size:11px}main,.masthead-inner{padding-left:0;padding-right:0}.masthead{background:#fff;color:var(--ink);border-bottom:2px solid var(--ink);padding:0 0 20px}.masthead .subtitle,.masthead .eyebrow,.brand small,.verdict small{color:var(--muted)}.verdict.fail{color:#9c4210}.verdict.pass{color:#1b6d51}.verdict.unknown{color:#82611a}.overview{gap:10px}.table-scroll{overflow:visible}.task-detail{break-inside:auto}.task-header{break-after:avoid}tr,.finding{break-inside:avoid}thead{display:table-header-group}.provenance{break-inside:avoid}}
"""


def _delta_class(comparison: dict[str, Any]) -> str:
    change = _numeric(comparison.get("change_pct"))
    if comparison.get("change_kind") == "from_zero" or (change is not None and change > 0):
        return "increase"
    return "decrease" if change is not None and change < 0 else "neutral"


def _html_stats(stats: dict[str, Any], metric: str, currency: str) -> str:
    value = _h(_format(stats.get("median"), metric, currency))
    complete = f"known {_h(stats.get('n', 0))} · missing {_h(stats.get('missing', 0))}"
    if stats.get("median") is None:
        return f'<span class="metric-value">{value}</span><span class="metric-spread">{complete}</span>'
    bounds = f"min {_h(_format(stats.get('min'), metric))} · max {_h(_format(stats.get('max'), metric))}"
    iqr = f"IQR {_h(_format(stats.get('p25'), metric))}–{_h(_format(stats.get('p75'), metric))}"
    return f'<span class="metric-value">{value}</span><span class="metric-spread">{bounds}</span><span class="metric-spread">{iqr} · {complete}</span>'


def _metric_table(task: dict[str, Any], currency: str) -> str:
    rows = []
    matched = task.get("status") == "matched"
    for metric in _metric_names(task):
        comparison = task.get("metrics", {}).get(metric, {})
        baseline = _html_stats(_summary(task, metric, "baseline"), metric, currency)
        candidate = _html_stats(_summary(task, metric, "candidate"), metric, currency)
        delta = _h(_change(comparison)) if matched else "unmatched"
        overlap = comparison.get("ranges_overlap")
        overlap_text = "Observed ranges overlap" if overlap is True else "Observed ranges do not overlap" if overlap is False else ""
        overlap_html = f'<span class="overlap">{overlap_text}</span>' if overlap_text and matched else ""
        emphasis = ' class="emphasis"' if metric == "cost" else ""
        rows.append(f'<tr{emphasis}><th scope="row">{_LABELS[metric]}</th><td>{baseline}</td><td>{candidate}</td><td><span class="delta {_delta_class(comparison)}">{delta}</span>{overlap_html}</td></tr>')
    caption = f"Metric comparison for {_h(task.get('task', 'unknown'))}"
    mix = _mix_lines(task)
    mix_html = '<div class="task-findings"><pre class="hash">' + _h(chr(10).join(mix)) + '</pre></div>' if mix else ""
    return mix_html + '<div class="table-scroll"><table class="metrics"><caption class="sr-only">' + caption + '</caption><thead><tr><th scope="col">Metric</th><th scope="col">Baseline</th><th scope="col">Candidate</th><th scope="col">Median change</th></tr></thead><tbody>' + "".join(rows) + '</tbody></table></div>'


def _finding_list(findings: list[dict[str, Any]], include_task: bool = False) -> str:
    if not findings:
        return '<p class="empty">No budget violations or evidence gaps were identified under the configured policy.</p>'
    parts = ['<ul class="findings">']
    for finding in findings:
        severity = finding.get("severity", "info")
        severity = severity if severity in {"error", "warning", "info"} else "info"
        code = finding.get("code", "")
        title = _TITLES.get(code, "Observation")
        scope = f' <span class="finding-scope">· {_h(finding.get("task") or "comparison")}</span>' if include_task else ""
        symbol = "!" if severity in {"error", "warning"} else "i"
        role = "Blocks release" if finding.get("blocking") else "Evidence gap" if finding.get("inconclusive") else "Observed signal"
        parts.append(f'<li class="finding {severity}"><span class="finding-icon" aria-hidden="true">{symbol}</span><div><h4>{_h(title)}{scope}</h4><p>{_h(finding.get("message", ""))}</p><span class="code">{_h(code)} · {role}</span></div></li>')
    parts.append("</ul>")
    return "".join(parts)


def _badge(label: str) -> str:
    style = "fail" if label == "Over budget" else "unknown" if label in {"Inconclusive", "Single sample", "Insufficient repetitions", "Unmatched"} else "pass"
    return f'<span class="badge {style}">{_h(label)}</span>'


def _cost_cell(task: dict[str, Any], side: str, currency: str) -> str:
    stats = _summary(task, "cost", side)
    number = _numeric(stats.get("median"))
    values = [_numeric(_summary(task, "cost", s).get("median")) for s in ("baseline", "candidate")]
    largest = max((v for v in values if v is not None), default=0)
    bar = ""
    if number is not None and largest > 0:
        width = max(0, min(100, number / largest * 100))
        higher = " higher" if side == "candidate" and values[0] is not None and number > values[0] else ""
        bar = f'<span class="cost-bar {side}{higher}" aria-hidden="true"><i style="width:{width:.2f}%"></i></span>'
    return f'<span class="number">{_h(_format(stats.get("median"), "cost", currency))}</span>{bar}'


def _matched_overview(tasks: list[dict[str, Any]], findings: list[dict[str, Any]], currency: str) -> str:
    if not tasks:
        return '<p class="empty">No tasks can be compared across the supplied cohorts.</p>'
    rows = []
    for task in tasks:
        comparison = task.get("metrics", {}).get("cost", {})
        label = _evidence_label(task, findings)
        rows.append('<tr>'
                    f'<th class="task-name" scope="row"><strong>{_h(task.get("task", "unknown"))}</strong></th>'
                    f'<td><span class="number">{_h(task.get("baseline_samples", 0))} / {_h(task.get("candidate_samples", 0))}</span><span class="sub">baseline / candidate</span></td>'
                    f'<td>{_cost_cell(task, "baseline", currency)}</td><td>{_cost_cell(task, "candidate", currency)}</td>'
                    f'<td><span class="delta {_delta_class(comparison)}">{_h(_change(comparison))}</span></td>'
                    f'<td>{_badge(label)}</td></tr>')
    return '<div class="table-scroll"><table><caption class="sr-only">Matched task cost comparison</caption><thead><tr><th scope="col">Task</th><th scope="col">Repetitions</th><th scope="col">Baseline median cost</th><th scope="col">Candidate median cost</th><th scope="col">Change</th><th scope="col">Evidence</th></tr></thead><tbody>' + "".join(rows) + '</tbody></table></div>'


def _task_detail(task: dict[str, Any], findings: list[dict[str, Any]], currency: str) -> str:
    related = [f for f in findings if f.get("task") == task.get("task")]
    models = task.get("models", {})
    tools = task.get("tools", {})
    footer = []
    for label, group in (("Models", models), ("Tools", tools)):
        baseline = ", ".join(_plain(x) for x in group.get("baseline", [])) or "none observed"
        candidate = ", ".join(_plain(x) for x in group.get("candidate", [])) or "none observed"
        footer.append(f'<p><strong>{label}</strong> · baseline: {_h(baseline)} · candidate: {_h(candidate)}</p>')
    status = "Matched task" if task.get("status") == "matched" else "Measurements only; this task is unmatched"
    body = (
        '<section class="task-detail"><div class="task-header"><div>'
        f'<h3>{_h(task.get("task", "unknown"))}</h3><p>{status} · {_h(_sample_label(task))} · '
        f'{_h(task.get("baseline_samples", 0))} baseline / {_h(task.get("candidate_samples", 0))} candidate repetitions</p></div>'
        f'{_badge(_evidence_label(task, findings))}</div>{_metric_table(task, currency)}'
    )
    if related:
        body += '<div class="task-findings">' + _finding_list(related) + '</div>'
    return body + '<div class="task-footer">' + "".join(footer) + '</div></section>'


def _policy_html(result: dict[str, Any]) -> str:
    policy = result.get("policy", {})
    minimum = policy.get("minimum_samples", policy.get("min_samples", "not specified"))
    lines = [f'<p>Minimum repetitions per cohort: <strong>{_h(minimum)}</strong>. Single-sample override: <strong>{"enabled" if policy.get("allow_single_sample") else "disabled"}</strong>.</p>']
    limits = policy.get("limits", {})
    rules = []
    for metric, limit in limits.items():
        if not isinstance(limit, dict):
            continue
        descriptions = []
        if "max_increase_pct" in limit:
            descriptions.append(f'median rise ≤ {_h(_format(limit["max_increase_pct"]))}%')
        if "max" in limit:
            descriptions.append(f'per-run maximum ≤ {_h(_format(limit["max"], metric, _currency(result)))}')
        if descriptions:
            rules.append(f'<li><strong>{_h(_LABELS.get(metric, metric))}</strong>: ' + "; ".join(descriptions) + '</li>')
    lines.append('<ul>' + "".join(rules) + '</ul>' if rules else '<p>No metric limits were supplied.</p>')
    return "".join(lines)


def render_html(result: dict[str, Any]) -> str:
    """Return a standalone report with escaped data and no executable content."""
    verdict = result.get("verdict", "INCONCLUSIVE")
    verdict_label = {"PASS": "Within budget", "OVER_BUDGET": "Over budget", "INCONCLUSIVE": "Inconclusive"}.get(verdict, "Inconclusive")
    style = {"PASS": "pass", "OVER_BUDGET": "fail"}.get(verdict, "unknown")
    summary = result.get("summary", {})
    findings = result.get("findings", [])
    tasks = result.get("tasks", [])
    matched = [task for task in tasks if task.get("status") == "matched"]
    unmatched = [task for task in tasks if task.get("status") != "matched"]
    currency = _currency(result)
    cards = [
        ("Matched tasks", summary.get("matched_tasks", len(matched)), "compared by explicit task identity"),
        ("Recorded runs", f'{summary.get("baseline_runs", 0)} / {summary.get("candidate_runs", 0)}', "baseline / candidate"),
        ("Budget violations", summary.get("blocking_findings", 0), "confirmed under the configured policy"),
        ("Evidence gaps", summary.get("inconclusive_findings", 0), "findings that prevent a full decision"),
    ]
    parts = [
        '<!doctype html><html lang="en"><head><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width,initial-scale=1">',
        '<meta http-equiv="Content-Security-Policy" content="default-src &#39;none&#39;; style-src &#39;unsafe-inline&#39;; img-src data:">',
        '<title>AgentCostWitness · Release cost comparison</title><style>' + _CSS + '</style></head><body>',
        '<header class="masthead"><div class="masthead-inner"><div class="brand"><span class="mark" aria-hidden="true">CW</span>AGENTCOSTWITNESS',
        f'<small>v{_h(result.get("tool_version", "0.1.0"))} · result schema {_h(result.get("schema_version", "1.0"))}</small></div>',
        '<div class="hero"><div><p class="eyebrow">Local release evidence</p><h1>Release cost comparison</h1>',
        '<p class="subtitle">Recorded agent runs, matched by task. Measure what changed, inspect the observed signals, and apply the budget you own.</p></div>',
        f'<div class="verdict {style}"><strong><span class="dot" aria-hidden="true"></span>{verdict_label}</strong><small>{_h(verdict)} · exit {_h(result.get("exit_code", 2))}</small></div></div></div></header><main>',
        '<div class="overview">',
    ]
    for label, value, description in cards:
        parts.append(f'<div class="stat"><span class="stat-label">{label}</span><strong>{_h(value)}</strong><small>{description}</small></div>')
    parts.append('</div>')
    if any(t.get("sample_quality") == "single_sample" for t in matched):
        parts.append('<aside class="notice"><strong>A single run is a single sample.</strong>These observations do not establish a repeatable change. Budget checks remain inconclusive unless the explicit single-sample override is enabled.</aside>')
    if not result.get("prices"):
        parts.append('<aside class="notice"><strong>No price file supplied.</strong>Token and call measurements remain available. Unknown monetary cost is never treated as zero.</aside>')
    selection = _selection_lines(result)
    if selection:
        parts.append('<aside class="notice"><strong>What was read.</strong>' + "<br>".join(_h(line) for line in selection) + '</aside>')
    parts.extend([
        '<div class="section-heading"><h2>Matched tasks</h2><p>One comparison per task · no pooled average</p></div><section class="panel">',
        _matched_overview(matched, findings, currency),
        '<p class="note">Cost medians use the same price file for both cohorts. Bars compare baseline and candidate within each task; they are not additive across tasks.</p></section>',
    ])
    global_findings = [f for f in findings if f.get("task") is None or not any(f.get("task") == t.get("task") for t in tasks)]
    if global_findings:
        parts.extend(['<div class="section-heading"><h2>Comparison findings</h2></div><section class="panel">', _finding_list(global_findings, include_task=True), '</section>'])
    if matched:
        parts.append('<div class="section-heading"><h2>Task evidence</h2><p>Medians · observed range · interquartile range</p></div>')
        parts.extend(_task_detail(task, findings, currency) for task in matched)
    if unmatched:
        parts.append('<div class="section-heading"><h2>Unmatched tasks</h2><p>Excluded from all matched-task comparisons</p></div>')
        parts.append('<aside class="notice">A baseline-only or candidate-only task has no comparable cohort. Its measurements are shown separately; no regression percentage is assigned.</aside>')
        parts.extend(_task_detail(task, findings, currency) for task in unmatched)
    prices = result.get("prices")
    if prices:
        price_html = (
            f'<p>Currency: <strong>{_h(currency)}</strong> · dated <strong>{_h(prices.get("as_of", "undated"))}</strong>.</p>'
            f'<p>Missing cache policy: <strong>{_h(prices.get("missing_cache", "unknown"))}</strong>.</p>'
            f'<p class="hash">Price file SHA-256<br>{_h(prices.get("sha256", "not recorded"))}</p>'
            '<p>Prices are supplied by the owner. These are text-token estimates, not an invoice; tool charges, hosting, discounts, and other billing categories are outside this estimate.</p>'
        )
    else:
        price_html = '<p>No price file was supplied. Token and call measurements can still support a policy; cost-based limits require sufficient pricing evidence.</p>'
    parts.extend([
        '<div class="provenance"><section class="panel"><h2>Price provenance</h2>', price_html,
        '</section><section class="panel"><h2>Applied budget policy</h2>', _policy_html(result), '</section></div>',
        '<footer class="footer"><strong>Read the evidence with its limits.</strong> Spread is descriptive, not a confidence interval or proof of statistical significance. Contributing signals can overlap and do not establish causality or allocate a dollar delta. Repeated tool calls indicate repetition, not a proven runaway loop. Budgets apply to exported observations; the report cannot prove that an export contains every operation.<br>Generated locally by AgentCostWitness. This report uses no scripts, external fonts, or remote assets.</footer>',
        '</main></body></html>\n',
    ])
    return "".join(parts)
