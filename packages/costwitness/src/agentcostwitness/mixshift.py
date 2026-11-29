# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Detect an overall change that is mostly a change in the mix of runs.

Two sides can differ because the work got cheaper, or because they hold a different
share of cheap and expensive kinds of run. This module compares each side's runs
group by group (project, model, entry point, with or without sub-agents) and says
when the overall number moves but the same group does not.

The rule (a heuristic: medians do not add up across groups, so no exact split
exists). For a metric M and a grouping key K, with the per-run values of M:

0. Key present: at least one group has runs on both sides. Two folders whose project
   names never meet cannot be compared by project, and the key is skipped.
1. Share move: the largest absolute change in any group's share of runs is at
   least 10 percentage points. Below that the mix did not shift and nothing is said.
2. Overall change: the median of M changes by at least 5 percent.
3. Usable groups: a group is compared when it has at least ``min_runs`` runs on
   both sides (the policy's required sample count). Usable groups must hold at
   least half of the runs of each side, otherwise no adjustment is possible.
4. Mix-adjusted change: the within-group median changes, averaged with each
   group's baseline share as weight (renormalised over the usable groups).
5. The change is MOSTLY EXPLAINED BY THE MIX when the mix-adjusted change is at
   most half the overall change in size, or has the opposite sign.

A within-group table is reported whenever rule 1 holds. The finding appears only
when rules 1 to 5 all hold.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Callable

from .model import Run

MIN_SHARE_MOVE = Decimal("0.10")
MIN_OVERALL_CHANGE_PCT = Decimal(5)
EXPLAINED_FRACTION = Decimal("0.5")
MIN_COVERAGE = Decimal("0.5")
KEYS = ("project", "model", "entrypoint", "subagents")
MAX_GROUPS_SHOWN = 12


def _median(values: list[Decimal]) -> Decimal:
    values = sorted(values)
    middle = len(values) // 2
    return values[middle] if len(values) % 2 else (values[middle - 1] + values[middle]) / 2


def _pct(baseline: Decimal, candidate: Decimal) -> Decimal | None:
    return None if baseline == 0 else (candidate - baseline) / baseline * 100


def analyse(baseline: list[Run], candidate: list[Run], metric: str, key: str, *, min_runs: int,
            label: Callable[[str], str]) -> dict[str, Any] | None:
    """One metric, one key. None when there is nothing to compare."""
    base = [(run.group.get(key), Decimal(run.metrics[metric])) for run in baseline
            if run.group.get(key) is not None and run.metrics.get(metric) is not None]
    cand = [(run.group.get(key), Decimal(run.metrics[metric])) for run in candidate
            if run.group.get(key) is not None and run.metrics.get(metric) is not None]
    if not base or not cand:
        return None
    groups: dict[str, dict[str, list[Decimal]]] = {}
    for side, rows in (("baseline", base), ("candidate", cand)):
        for group, value in rows:
            groups.setdefault(group, {"baseline": [], "candidate": []})[side].append(value)
    if not any(g["baseline"] and g["candidate"] for g in groups.values()):
        return None  # no group exists on both sides (for example two different folders): nothing to compare
    overall_b, overall_c = _median([v for _, v in base]), _median([v for _, v in cand])
    overall = _pct(overall_b, overall_c)
    rows = []
    move = Decimal(0)
    usable = []
    for group in sorted(groups):
        b, c = groups[group]["baseline"], groups[group]["candidate"]
        share_b, share_c = Decimal(len(b)) / len(base), Decimal(len(c)) / len(cand)
        move = max(move, abs(share_c - share_b))
        row = {"group": label(group), "baseline_runs": len(b), "candidate_runs": len(c),
               "baseline_share": share_b, "candidate_share": share_c,
               "baseline_median": _median(b) if b else None, "candidate_median": _median(c) if c else None,
               "change_pct": _pct(_median(b), _median(c)) if b and c else None,
               "compared": len(b) >= min_runs and len(c) >= min_runs}
        if row["compared"] and row["change_pct"] is not None:
            usable.append((share_b, row["change_pct"], len(b), len(c)))
        else:
            row["compared"] = False
        rows.append(row)
    cover_b = Decimal(sum(u[2] for u in usable)) / len(base)
    cover_c = Decimal(sum(u[3] for u in usable)) / len(cand)
    adjusted = None
    status = "mix_unchanged"
    differs = move >= MIN_SHARE_MOVE
    explained = False
    if differs:
        if not usable or min(cover_b, cover_c) < MIN_COVERAGE:
            status = "too_few_runs_per_group"
        elif overall is None:
            status = "baseline_median_zero"
        else:
            weight = sum(u[0] for u in usable)
            adjusted = sum(u[0] * u[1] for u in usable) / weight
            status = "within_group_change_reported"
            explained = (abs(overall) >= MIN_OVERALL_CHANGE_PCT
                         and (abs(adjusted) <= EXPLAINED_FRACTION * abs(overall) or adjusted * overall < 0))
            if explained:
                status = "mostly_explained_by_mix"
    # Keep the report readable: groups that were compared, largest first, and one roll-up of the rest.
    shown = sorted((r for r in rows if r["compared"]), key=lambda r: -(r["baseline_runs"] + r["candidate_runs"]))[:MAX_GROUPS_SHOWN]
    rest = [r for r in rows if r not in shown]
    other = {"groups": len(rest), "baseline_runs": sum(r["baseline_runs"] for r in rest),
             "candidate_runs": sum(r["candidate_runs"] for r in rest),
             "reason": "fewer than the required runs on one side"} if rest else None
    rows = shown
    return {"metric": metric, "key": key, "baseline_runs": len(base), "candidate_runs": len(cand),
            "overall": {"baseline_median": overall_b, "candidate_median": overall_c, "change_pct": overall},
            "largest_share_move": move, "mix_differs": differs, "mix_adjusted_change_pct": adjusted,
            "usable_coverage": {"baseline": cover_b, "candidate": cover_c},
            "explained_by_mix": explained, "status": status, "groups": rows, "other_groups": other}


def analyse_task(baseline: list[Run], candidate: list[Run], metrics: list[str], *, min_runs: int,
                 label: Callable[[str, str], str]) -> list[dict[str, Any]]:
    """Every (metric, key) pair whose mix moved. Empty for runs without grouping labels."""
    if not any(run.group for run in baseline + candidate):
        return []
    out = []
    for metric in metrics:
        for key in KEYS:
            item = analyse(baseline, candidate, metric, key, min_runs=min_runs, label=lambda g, k=key: label(k, g))
            if item is not None and item["mix_differs"]:
                out.append(item)
    return out
