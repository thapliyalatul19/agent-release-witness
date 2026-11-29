# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""The decision: apply a policy to the evidence it names.

Three rules shape everything here.

1. Evidence that is missing, unreadable, stale or inconclusive never counts
   as a pass. The check is INCOMPLETE.
2. A waiver covers one finding code in one check, has an owner, a reason and
   an expiry date, and stops working the day after that date.
3. A waiver never covers missing evidence. Only a finding can be waived.
"""

from __future__ import annotations

import glob
import os
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any, List, Optional, Tuple

from .model import INCONCLUSIVE, RANK, Evidence, EvidenceError, Finding
from .policy import Check, Policy, Waiver
from .readers import load_evidence

PASS = "PASS"
BLOCKED = "BLOCKED"
INCOMPLETE = "INCOMPLETE"
SKIPPED = "SKIPPED"

EXIT = {PASS: 0, BLOCKED: 1, INCOMPLETE: 2}
EXIT_USAGE = 64

SOON_DAYS = 7


@dataclass
class Judged:
    """One finding with the gate's ruling on it."""

    finding: Finding
    severity: str  # after policy overrides
    file: str
    state: str  # "blocks", "waived" or "noted"
    waiver: Optional[Waiver] = None
    note: str = ""


@dataclass
class Gap:
    """A reason a check has no usable evidence."""

    code: str
    message: str
    file: str = ""


@dataclass
class CheckResult:
    check: Check
    status: str
    files: List[Evidence] = field(default_factory=list)
    findings: List[Judged] = field(default_factory=list)
    gaps: List[Gap] = field(default_factory=list)

    @property
    def blocking(self) -> List[Judged]:
        return [j for j in self.findings if j.state == "blocks"]

    @property
    def waived(self) -> List[Judged]:
        return [j for j in self.findings if j.state == "waived"]


@dataclass
class WaiverUse:
    waiver: Waiver
    state: str  # "active", "expired", "too-long", "unused"
    used: int = 0
    days_left: int = 0


@dataclass
class Decision:
    verdict: str
    release: str
    policy: Policy
    checks: List[CheckResult]
    waivers: List[WaiverUse]
    today: date
    generated_at: datetime
    headline: str = ""

    @property
    def exit_code(self) -> int:
        return EXIT[self.verdict]


def _relative(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def _expand(check: Check, root: Path) -> Tuple[List[Path], List[str]]:
    """The files a check names, and the entries under ``files`` that match nothing."""
    found = {}
    unmatched = []
    for pattern in check.files:
        target = pattern if os.path.isabs(pattern) else str(root / pattern)
        hits = [Path(hit) for hit in glob.glob(target, recursive=True)]
        hits = [path for path in hits if path.is_file()]
        if not hits:
            unmatched.append(pattern)
        for path in hits:
            found[str(path.resolve())] = path
    return [found[key] for key in sorted(found)], unmatched


def _age_gap(evidence: Evidence, path: Path, limit: Optional[float], now: datetime, shown: str) -> Optional[Gap]:
    if limit is None:
        return None
    stamp = evidence.generated_at
    source = "its own timestamp"
    if stamp is None:
        stamp = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
        source = "the file's modified time"
    hours = (now - stamp).total_seconds() / 3600
    if hours > limit:
        return Gap("STALE_EVIDENCE", f"{hours:.1f} hours old by {source}, limit {limit:g} hours.", shown)
    return None


def _find_waiver(check_id: str, finding: Finding, waivers: List[WaiverUse]) -> Optional[WaiverUse]:
    """The best waiver for a finding: an active one wins over an expired one."""
    best = None
    for use in waivers:
        w = use.waiver
        if w.check != check_id or w.code != finding.code:
            continue
        if not fnmatchcase(finding.subject or "", w.subject):
            continue
        if use.state == "active":
            return use
        best = best or use
    return best


def _judge_check(check: Check, root: Path, waivers: List[WaiverUse], now: datetime) -> CheckResult:
    result = CheckResult(check=check, status=PASS)
    paths, unmatched = _expand(check, root)
    if not paths:
        if not check.required:
            result.status = SKIPPED
            return result
        result.gaps.append(Gap("MISSING_EVIDENCE", f"No file matches {', '.join(check.files)}."))
    else:
        # A policy that names three files and finds one has not seen the evidence it asked for.
        for pattern in unmatched:
            result.gaps.append(Gap("MISSING_EVIDENCE", f"No file matches {pattern}."))
        if len(paths) < check.min_files:
            result.gaps.append(Gap("MISSING_EVIDENCE", f"{len(paths)} file found, the policy needs at least {check.min_files}."))

    threshold = RANK[check.fail_on]
    for path in paths:
        shown = _relative(path, root)
        try:
            evidence = load_evidence(path, check.kind)
        except EvidenceError as error:
            code = "WRONG_KIND" if str(error).startswith("expected ") else "UNREADABLE_EVIDENCE"
            result.gaps.append(Gap(code, str(error)[0].upper() + str(error)[1:] + ("" if str(error).endswith(".") else "."), shown))
            continue
        evidence.path = shown
        result.files.append(evidence)
        stale = _age_gap(evidence, path, check.max_age_hours, now, shown)
        if stale:
            result.gaps.append(stale)
        if evidence.status == INCONCLUSIVE:
            result.gaps.append(Gap("INCONCLUSIVE_EVIDENCE", evidence.summary, shown))
        for finding in evidence.findings:
            severity = check.severity.get(finding.code, finding.severity)
            overridden = finding.code in check.severity
            blocks = RANK[severity] >= threshold or (finding.tool_blocked and not overridden)
            judged = Judged(finding=finding, severity=severity, file=shown, state="blocks" if blocks else "noted")
            if blocks:
                use = _find_waiver(check.id, finding, waivers)
                if use is not None:
                    use.used += 1
                    judged.waiver = use.waiver
                    if use.state == "active":
                        judged.state = "waived"
                    elif use.state == "expired":
                        judged.note = f"The waiver by {use.waiver.owner} expired on {use.waiver.expires.isoformat()}."
                    else:
                        judged.note = f"The waiver by {use.waiver.owner} is ignored: it runs past the policy's waiver length limit."
            result.findings.append(judged)

    if result.blocking:
        result.status = BLOCKED
    elif result.gaps:
        result.status = INCOMPLETE
    return result


def evaluate(policy: Policy, root: Any = None, now: Optional[datetime] = None) -> Decision:
    """Apply ``policy`` to the files under ``root`` (default: the policy's folder)."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    today = now.date()
    root = Path(root) if root is not None else Path(policy.path).resolve().parent

    uses = []
    for waiver in policy.waivers:
        left = (waiver.expires - today).days
        if left < 0:
            state = "expired"
        elif waiver.expires > today + timedelta(days=policy.max_waiver_days):
            state = "too-long"
        else:
            state = "active"
        uses.append(WaiverUse(waiver=waiver, state=state, days_left=left))

    results = [_judge_check(check, root, uses, now) for check in policy.checks]
    for use in uses:
        if use.used == 0 and use.state == "active":
            use.state = "unused"

    judged = [r for r in results if r.status != SKIPPED]
    blocked = [r for r in judged if r.status == BLOCKED]
    incomplete = [r for r in judged if r.gaps]
    if blocked:
        verdict = BLOCKED
        count = sum(len(r.blocking) for r in blocked)
        headline = f"{count} finding{'s' if count != 1 else ''} block{'s' if count == 1 else ''} the release in {len(blocked)} of {len(judged)} checks."
        if incomplete:
            headline += f" {len(incomplete)} check{'s' if len(incomplete) != 1 else ''} also lack{'s' if len(incomplete) == 1 else ''} usable evidence."
    elif incomplete:
        verdict = INCOMPLETE
        headline = f"{len(incomplete)} of {len(judged)} checks lack usable evidence. Nothing blocks, and nothing is proven."
    elif not judged:
        verdict = INCOMPLETE
        headline = "No evidence was read. Every check is optional and none found a file."
    else:
        verdict = PASS
        waived = sum(len(r.waived) for r in judged)
        headline = f"All {len(judged)} checks pass."
        if waived:
            headline = f"All {len(judged)} checks pass, with {waived} finding{'s' if waived != 1 else ''} waived."
    return Decision(
        verdict=verdict,
        release=policy.release,
        policy=policy,
        checks=results,
        waivers=uses,
        today=today,
        generated_at=now,
        headline=headline,
    )
