# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Descriptive per-task comparisons and explicit, fail-closed budget decisions."""

from __future__ import annotations

import hashlib
from collections import Counter, defaultdict
from dataclasses import dataclass
from decimal import Decimal, localcontext
from typing import Any

from . import SCHEMA_VERSION, TOOL, __version__
from .config import Policy, PriceBook
from .measure import ATTEMPT_ATTRIBUTE, RETRY_ATTRIBUTE, TASK_ATTRIBUTE, Measurement, measure
from .mixshift import analyse_task
from .model import Dataset, METRICS, START_METRICS, TRANSCRIPT_METRICS, Number, Run


@dataclass
class Observed:
    """One side after measuring: its runs plus where they came from.

    ``compare`` builds this from a trace Dataset. A streamed folder of agent
    transcripts builds it directly (see ``scan.py``), so no side has to be held
    in memory as spans. ``selection`` is the plain account of what was left out.
    """

    measurement: Measurement
    files: int
    spans: int
    duplicates: int
    fingerprints: tuple
    selection: dict | None = None
    unusable_share_exceeded: bool = False


def _label(value: str, kind: str, show: bool) -> str:
    digest = hashlib.sha256((kind + ":" + value).encode("utf-8")).hexdigest()[:16]
    if show:
        clean = "".join(c for c in value if c.isprintable())
        return clean if clean == value and len(clean) <= 160 else f"{clean[:140] or kind}-{digest}"
    return f"{kind}-{digest}"


def _quantile(values: list[Decimal], fraction: Decimal) -> Decimal:
    index = (len(values) - 1) * fraction
    lo = int(index)
    hi = min(lo + 1, len(values) - 1)
    return values[lo] + (values[hi] - values[lo]) * (index - lo)


def _stats(runs: list[Run], metric: str) -> dict[str, Any]:
    values = sorted(Decimal(run.metrics[metric]) for run in runs if run.metrics.get(metric) is not None)
    result: dict[str, Any] = {"n": len(values), "missing": len(runs) - len(values)}
    for name, fraction in (("min", Decimal(0)), ("p25", Decimal("0.25")),
                           ("median", Decimal("0.5")), ("p75", Decimal("0.75")), ("max", Decimal(1))):
        result[name] = _quantile(values, fraction) if values else None
    return result


def _change(baseline: Number | None, candidate: Number | None) -> tuple[Decimal | None, str]:
    if baseline is None or candidate is None:
        return None, "unknown"
    if baseline == 0:
        return (Decimal(0), "equal_zero") if candidate == 0 else (None, "from_zero")
    return (Decimal(candidate) - Decimal(baseline)) / Decimal(baseline) * 100, "relative"


def _metric(baseline: list[Run], candidate: list[Run], key: str) -> dict[str, Any]:
    base, cand = _stats(baseline, key), _stats(candidate, key)
    change, kind = _change(base["median"], cand["median"])
    overlap = None
    if base["n"] and cand["n"]:
        overlap = max(base["min"], cand["min"]) <= min(base["max"], cand["max"])
    return {"baseline": base, "candidate": cand, "change_pct": change,
            "change_kind": kind, "ranges_overlap": overlap}


def _finding(code: str, task: str | None, message: str, *, metric: str | None = None,
             baseline: Number | None = None, candidate: Number | None = None,
             severity: str = "info", blocking: bool = False,
             inconclusive: bool = False, evidence: dict[str, Any] | None = None) -> dict[str, Any]:
    pct, _ = _change(baseline, candidate)
    return {"code": code, "severity": severity, "task": task,
            "baseline": baseline, "candidate": candidate, "change_pct": pct,
            "metric": metric, "message": message, "blocking": blocking,
            "inconclusive": inconclusive, "evidence": evidence or {}}


def _complete(metric: dict[str, Any]) -> bool:
    return all(metric[side]["n"] > 0 and metric[side]["missing"] == 0 for side in ("baseline", "candidate"))


def _signals(task: dict[str, Any], baseline: list[Run], candidate: list[Run], show: bool) -> list[dict[str, Any]]:
    result = []
    metrics = task["metrics"]
    specs = (
        ("MORE_MODEL_CALLS", "model_calls", "More model calls were observed per run."),
        ("LONGER_PROMPTS", "input_tokens_per_call", "Mean input tokens per call increased; call mix can also change this measure."),
        ("MORE_OUTPUT_TOKENS", "output_tokens", "More output tokens were observed per run."),
        ("MORE_RETRIES", "retries", "More explicitly marked retry calls were observed per run."),
    )
    for code, metric, message in specs:
        record = metrics[metric]
        base, cand = record["baseline"]["median"], record["candidate"]["median"]
        if _complete(record) and cand > base:
            result.append(_finding(code, task["task"], message, metric=metric, baseline=base, candidate=cand,
                                   evidence={"statistic": "median", "ranges_overlap": record["ranges_overlap"],
                                             "interpretation": "observed_signal_not_proven_cause"}))
    cache = metrics["cache_hit_ratio"]
    if _complete(cache) and cache["candidate"]["median"] < cache["baseline"]["median"]:
        base, cand = cache["baseline"]["median"], cache["candidate"]["median"]
        result.append(_finding("CACHE_HIT_LOSS", task["task"], "The observed cache-read share of input tokens fell.",
                               metric="cache_hit_ratio", baseline=base, candidate=cand,
                               evidence={"percentage_point_change": (cand - base) * 100,
                                         "interpretation": "observed_signal_not_proven_cause"}))
    tools = metrics["max_tool_repetitions"]
    if _complete(tools) and tools["candidate"]["median"] >= 3 and tools["candidate"]["median"] > tools["baseline"]["median"]:
        result.append(_finding("TOOL_REPETITION", task["task"],
                               "Repeated calls to the same tool increased. Inspect for an unintended loop; repetition alone does not prove one.",
                               metric="max_tool_repetitions", baseline=tools["baseline"]["median"], candidate=tools["candidate"]["median"],
                               evidence={"minimum_candidate_repetitions": 3}))

    def mix(runs: list[Run]) -> dict[str, Decimal] | None:
        if any(run.metrics["model_calls"] is None or sum(run.models.values()) != run.metrics["model_calls"] for run in runs):
            return None
        counts: Counter[str] = Counter()
        for run in runs:
            counts.update(run.models)
        total = sum(counts.values())
        return {key: Decimal(value) / total for key, value in counts.items()} if total else None

    base_mix, cand_mix = mix(baseline), mix(candidate)
    if base_mix is not None and cand_mix is not None and base_mix != cand_mix:
        rows = [{"model": _label(key, "model", show), "baseline_share": base_mix.get(key, Decimal(0)),
                 "candidate_share": cand_mix.get(key, Decimal(0))} for key in sorted(base_mix.keys() | cand_mix.keys())]
        result.append(_finding("MODEL_SWAP", task["task"], "The observed model set or share of model calls changed.",
                               evidence={"model_mix": rows, "interpretation": "observed_signal_not_proven_cause"}))
    return result


def _plain(value: Any) -> Any:
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value


def _observe(data: "Dataset | Observed", prices: PriceBook | None, *, task_attribute: str,
             retry_attribute: str, attempt_attribute: str) -> Observed:
    if isinstance(data, Observed):
        return data
    return Observed(measure(data, prices, task_attribute=task_attribute, retry_attribute=retry_attribute,
                            attempt_attribute=attempt_attribute),
                    len(data.fingerprints), len(data.spans), data.duplicates, tuple(data.fingerprints))


# Metrics the mix-shift check always looks at, besides every budgeted metric that has data.
MIX_HEADLINE = ("first_call_tokens", "input_tokens", "model_calls")


def _mix_findings(task: dict[str, Any], rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One finding per metric: the grouping key that best explains the change."""
    out = []
    for metric in dict.fromkeys(row["metric"] for row in rows):
        fired = sorted((r for r in rows if r["metric"] == metric and r["explained_by_mix"]),
                       key=lambda r: abs(r["mix_adjusted_change_pct"]))
        if not fired:
            continue
        best = fired[0]
        overall = best["overall"]
        out.append(_finding(
            "MIX_SHIFT", task["task"],
            f"The change in {metric} is mostly explained by a shift in the mix of runs by {best['key']}: "
            f"{overall['change_pct']:+.1f}% overall, {best['mix_adjusted_change_pct']:+.1f}% within the same {best['key']}. "
            "Select like-for-like runs before reading it as a saving or a regression.",
            metric=metric, baseline=overall["baseline_median"], candidate=overall["candidate_median"],
            severity="warning", inconclusive=True,
            evidence={"key": best["key"], "mix_adjusted_change_pct": best["mix_adjusted_change_pct"],
                      "largest_share_move": best["largest_share_move"],
                      "also_explained_by": [r["key"] for r in fired[1:]],
                      "rule": "share move >= 10 points, overall median change >= 5%, within-group change <= half of it or opposite in sign",
                      "interpretation": "heuristic_medians_do_not_decompose"}))
    return out


def _compare(baseline: "Dataset | Observed", candidate: "Dataset | Observed", *, prices: PriceBook | None,
             policy: Policy, task_attribute: str = TASK_ATTRIBUTE, retry_attribute: str = RETRY_ATTRIBUTE,
             attempt_attribute: str = ATTEMPT_ATTRIBUTE, show_labels: bool = False) -> dict[str, Any]:
    sides = {side: _observe(data, prices, task_attribute=task_attribute, retry_attribute=retry_attribute,
                            attempt_attribute=attempt_attribute)
             for side, data in (("baseline", baseline), ("candidate", candidate))}
    observed = {side: obs.measurement for side, obs in sides.items()}
    groups: dict[str, dict[str, list[Run]]] = {"baseline": defaultdict(list), "candidate": defaultdict(list)}
    findings: list[dict[str, Any]] = []
    for side, data in observed.items():
        for run in data.runs:
            groups[side][run.task].append(run)
        for reason, count in sorted(Counter(issue.reason for issue in data.issues).items()):
            findings.append(_finding("DATA_INCOMPLETE", None,
                                     "Some traces could not be assigned to one explicit task.",
                                     severity="warning", inconclusive=True,
                                     evidence={"side": side, "reason": reason, "runs_affected": count}))
    for side, obs in sides.items():
        if obs.unusable_share_exceeded:
            share = (obs.selection or {}).get("unusable_share")
            findings.append(_finding("DATA_INCOMPLETE", None,
                                     "More than half of the transcript files that were opened held no model call or could not be read; "
                                     "this side cannot speak for the sessions it was meant to cover.",
                                     severity="warning", inconclusive=True,
                                     evidence={"side": side, "reason": "too_many_unusable_files", "unusable_share": share,
                                               "threshold": (obs.selection or {}).get("unusable_threshold")}))
    base_ids = {run.trace_id for run in observed["baseline"].runs}
    cand_ids = {run.trace_id for run in observed["candidate"].runs}
    shared = base_ids & cand_ids
    if shared:
        findings.append(_finding("SHARED_RUN_IDS", None,
                                 "Both cohorts contain the same trace identities; these are not independent repetitions.",
                                 severity="warning", inconclusive=True, evidence={"shared_run_count": len(shared)}))
    matched = groups["baseline"].keys() & groups["candidate"].keys()
    if not matched:
        findings.append(_finding("NO_MATCHED_TASKS", None, "No task has a run in both cohorts.", severity="warning", inconclusive=True))
    tasks = []
    has_start = any(run.metrics.get(name) is not None for data in observed.values() for run in data.runs
                    for name in START_METRICS)
    names = METRICS + START_METRICS if has_start or any(m in policy.limits for m in START_METRICS) else METRICS
    if any(run.metrics.get(name) is not None for data in observed.values() for run in data.runs
           for name in TRANSCRIPT_METRICS) or any(m in policy.limits for m in TRANSCRIPT_METRICS):
        names = names + TRANSCRIPT_METRICS
    for raw_task in sorted(groups["baseline"].keys() | groups["candidate"].keys()):
        base_runs, cand_runs = groups["baseline"].get(raw_task, []), groups["candidate"].get(raw_task, [])
        matched_task = bool(base_runs and cand_runs)
        enough = min(len(base_runs), len(cand_runs)) >= policy.required_samples
        single = matched_task and min(len(base_runs), len(cand_runs)) == 1
        label = _label(raw_task, "task", show_labels)
        task = {"task": label, "status": "matched" if matched_task else "baseline_only" if base_runs else "candidate_only",
                "baseline_samples": len(base_runs), "candidate_samples": len(cand_runs),
                "sample_quality": "unmatched" if not matched_task else "single_sample" if single else "repeated" if enough else "insufficient",
                "metrics": {metric: _metric(base_runs, cand_runs, metric) for metric in names},
                "models": {side: sorted({_label(key, "model", show_labels) for run in runs for key in run.models})
                           for side, runs in (("baseline", base_runs), ("candidate", cand_runs))},
                "tools": {side: sorted({_label(key, "tool", show_labels) for run in runs for key in run.tools})
                          for side, runs in (("baseline", base_runs), ("candidate", cand_runs))}}
        tasks.append(task)
        if not matched_task:
            findings.append(_finding("UNMATCHED_TASK", label,
                                     "Task appears on only one side and is excluded from every comparison and budget.",
                                     severity="warning", inconclusive=policy.unmatched_tasks == "inconclusive",
                                     baseline=len(base_runs), candidate=len(cand_runs),
                                     evidence={"present_in": "baseline" if base_runs else "candidate"}))
            continue
        if not enough:
            findings.append(_finding("INSUFFICIENT_SAMPLES", label,
                                     "Too few independent runs for the configured budget decision; this is a single sample comparison." if single else
                                     "Too few independent runs for the configured budget decision.",
                                     severity="warning", inconclusive=True, baseline=len(base_runs), candidate=len(cand_runs),
                                     evidence={"required_per_side": policy.required_samples, "single_sample": single}))
        structural = any(issue.metric is None for run in base_runs + cand_runs for issue in run.issues)
        reused = any(run.trace_id in shared for run in base_runs + cand_runs)
        for side, runs in (("baseline", base_runs), ("candidate", cand_runs)):
            reasons: Counter[tuple[str, str | None]] = Counter((issue.reason, issue.metric) for run in runs for issue in run.issues)
            for (reason, metric), count in sorted(reasons.items(), key=lambda item: (item[0][0], item[0][1] or "")):
                assumed = reason == "cache_assumed_zero"
                inconclusive = not assumed and (metric is None or metric in policy.limits)
                findings.append(_finding("DATA_INCOMPLETE", label,
                                         "Pricing explicitly assumes absent cache counters are zero." if assumed else
                                         "An observed data gap limits the comparison; see the reason and affected metric.",
                                         metric=metric, severity="info" if assumed else "warning", inconclusive=inconclusive,
                                         evidence={"side": side, "reason": reason, "runs_affected": count}))
        for metric, rules in policy.limits.items():
            record = task["metrics"][metric]
            complete = _complete(record)
            if not complete:
                findings.append(_finding("DATA_INCOMPLETE", label,
                                         "A configured budget has missing measurements and cannot be decided.",
                                         metric=metric, severity="warning", inconclusive=True,
                                         evidence={"reason": "incomplete_budget_metric", "baseline_complete": record["baseline"]["n"],
                                                   "candidate_complete": record["candidate"]["n"], "baseline_total": len(base_runs), "candidate_total": len(cand_runs)}))
            if not complete or not enough or structural or reused:
                continue
            for rule, limit in rules.items():
                statistic = "max" if rule == "max" else "median"
                base, cand = record["baseline"][statistic], record["candidate"][statistic]
                threshold = limit if rule == "max" else base * (1 + limit / 100)
                if cand > threshold:
                    findings.append(_finding("BUDGET_EXCEEDED", label,
                                             "A candidate run exceeds the absolute cap." if rule == "max" else
                                             "The candidate median exceeds the permitted increase over the baseline median.",
                                             metric=metric, baseline=base, candidate=cand, severity="error", blocking=True,
                                             evidence={"rule": rule, "limit": limit, "threshold": threshold, "statistic": statistic,
                                                       "change_kind": _change(base, cand)[1], "ranges_overlap": record["ranges_overlap"],
                                                       "sample_policy": "explicit_single_sample_opt_in" if policy.allow_single_sample else "repeated_samples",
                                                       "statistical_significance": "not_tested"}))
        if not structural:
            findings.extend(_signals(task, base_runs, cand_runs, show_labels))
        if has_start:
            wanted = [m for m in dict.fromkeys((*MIX_HEADLINE, *policy.limits)) if m in names
                      and task["metrics"][m]["baseline"]["n"] and task["metrics"][m]["candidate"]["n"]]
            mix = analyse_task(base_runs, cand_runs, wanted, min_runs=policy.required_samples,
                               label=lambda key, value: _label(value, key, show_labels))
            if mix:
                task["mix_shift"] = mix
                findings.extend(_mix_findings(task, mix))
    blocked = sum(finding["blocking"] for finding in findings)
    incomplete = sum(finding["inconclusive"] for finding in findings)
    verdict = "OVER_BUDGET" if blocked else "INCONCLUSIVE" if incomplete else "PASS"
    summary = {"matched_tasks": len(matched),
               "unmatched_baseline": len(groups["baseline"].keys() - groups["candidate"].keys()),
               "unmatched_candidate": len(groups["candidate"].keys() - groups["baseline"].keys()),
               "baseline_runs": len(observed["baseline"].runs) + observed["baseline"].unassigned_runs,
               "candidate_runs": len(observed["candidate"].runs) + observed["candidate"].unassigned_runs,
               "blocking_findings": blocked, "inconclusive_findings": incomplete}
    result = {"schema_version": SCHEMA_VERSION, "tool": TOOL, "tool_version": __version__,
              "verdict": verdict, "exit_code": {"PASS": 0, "OVER_BUDGET": 1, "INCONCLUSIVE": 2}[verdict],
              "summary": summary, "prices": prices.metadata() if prices else None, "policy": policy.as_dict(),
              "settings": {"task_attribute": _label(task_attribute, "attribute", True),
                           "retry_attribute": _label(retry_attribute, "attribute", True),
                           "attempt_attribute": _label(attempt_attribute, "attribute", True),
                           "labels": "visible" if show_labels else "pseudonymous", "statistics": "descriptive_not_significance_tests"},
              "sources": {side: {"files": obs.files, "spans": obs.spans,
                                  "duplicates": obs.duplicates, "sha256": list(obs.fingerprints)}
                          for side, obs in sides.items()},
              "tasks": tasks, "findings": findings}
    if any(obs.selection for obs in sides.values()):
        result["selection"] = {side: obs.selection for side, obs in sides.items() if obs.selection}
    return _plain(result)


def compare(baseline: "Dataset | Observed", candidate: "Dataset | Observed", *, prices: PriceBook | None,
            policy: Policy, task_attribute: str = TASK_ATTRIBUTE, retry_attribute: str = RETRY_ATTRIBUTE,
            attempt_attribute: str = ATTEMPT_ATTRIBUTE, show_labels: bool = False) -> dict[str, Any]:
    with localcontext() as context:
        context.prec = 64
        return _compare(baseline, candidate, prices=prices, policy=policy,
                        task_attribute=task_attribute, retry_attribute=retry_attribute,
                        attempt_attribute=attempt_attribute, show_labels=show_labels)

