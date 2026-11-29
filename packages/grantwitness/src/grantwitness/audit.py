# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Compare what an agent holds with what it used.

Finding codes are stable and safe to match on in CI:

    UNGRANTED_CALL     high    a tool was called that the allowlist does not grant
    UNLISTED_CALL      high    a tool was called that the server does not offer
    LIMIT_EXCEEDED     high    a call's arguments break a declared limit
    LIMIT_UNCHECKABLE  medium  a declared limit could not be evaluated for a call (value redacted,
                               argument missing, or a value that cannot be compared). It never
                               fails the gate, but the result is INCONCLUSIVE, never PASS
    UNUSED_GRANT       by risk a granted tool was never called
                               (destructive: high, write or unannotated: medium, read-only: low)
    EXPOSED_UNGRANTED  medium  the server offers a tool the allowlist does not grant (read-only: low)
    STALE_GRANT        low     an allowlist entry matches no tool the server offers
    CAPTURE_INCOMPLETE medium  a source log is known to be cut short or to have lost records, so an
                               "unused" finding from it may be wrong. It never fails the gate, but the
                               result is INCONCLUSIVE, never PASS. A log of an older format ("unknown"
                               completeness) does not trigger it

The gate fails on any high finding. ``strict`` also fails on medium, except LIMIT_UNCHECKABLE,
which makes the result INCONCLUSIVE instead, as does CAPTURE_INCOMPLETE. FAIL wins over INCONCLUSIVE.
"""
from __future__ import annotations

import fnmatch
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

from .catalog import Tool, apply_overrides, make_tool, unknown_tool
from .policy import _MISSING, Policy, _check_value, _lookup

CODES = ("UNGRANTED_CALL", "UNLISTED_CALL", "LIMIT_EXCEEDED", "LIMIT_UNCHECKABLE", "UNUSED_GRANT", "EXPOSED_UNGRANTED", "STALE_GRANT", "CAPTURE_INCOMPLETE")
PASS, FAIL, INCONCLUSIVE = "PASS", "FAIL", "INCONCLUSIVE"
EXIT = {PASS: 0, FAIL: 1, INCONCLUSIVE: 2}
LOW_EVIDENCE = 20
_ORDER = {"high": 0, "medium": 1, "low": 2}
_GLOB = set("*?[")


class AuditError(ValueError):
    """The inputs give nothing to compare against."""


@dataclass
class Finding:
    code: str
    severity: str
    tool: str
    message: str
    detail: list = field(default_factory=list)
    gates: bool = False

    def to_dict(self) -> dict:
        return {
            "code": self.code,
            "severity": self.severity,
            "tool": self.tool,
            "message": self.message,
            "detail": self.detail,
            "gates": self.gates,
        }


@dataclass
class Row:
    tool: Tool
    offered: Optional[bool]  # None when there is no catalog
    granted: bool
    calls: int = 0
    ok: int = 0
    errors: int = 0
    last_ts: str = ""
    status: str = ""

    def to_dict(self) -> dict:
        return {
            "tool": self.tool.name,
            "risk": self.tool.risk,
            "severity": self.tool.severity,
            "risk_note": self.tool.risk_note,
            "offered": self.offered,
            "granted": self.granted,
            "calls": self.calls,
            "ok": self.ok,
            "errors": self.errors,
            "last_used": self.last_ts,
            "status": self.status,
        }


@dataclass
class Report:
    agent: str
    verdict: str
    headline: str
    findings: list
    rows: list
    warnings: list
    summary: dict
    catalog_source: str
    has_allowlist: bool
    strict: bool
    policy: Policy
    observed: dict  # tool -> argument -> [min, max] for numeric arguments
    generated_at: str
    incomplete: dict = field(default_factory=dict)  # source log -> reasons its recording is incomplete

    @property
    def exit_code(self) -> int:
        return EXIT[self.verdict]

    def by_code(self, code: str) -> list:
        return [f for f in self.findings if f.code == code]

    def to_dict(self) -> dict:
        from . import __version__

        return {
            "tool": "grantwitness",
            "version": __version__,
            "generated_at": self.generated_at,
            "agent": self.agent,
            "verdict": self.verdict,
            "exit_code": self.exit_code,
            "headline": self.headline,
            "strict": self.strict,
            "catalog_source": self.catalog_source,
            "has_allowlist": self.has_allowlist,
            "summary": self.summary,
            "findings": [f.to_dict() for f in self.findings],
            "tools": [r.to_dict() for r in self.rows],
            "warnings": self.warnings,
            "incomplete_sources": [{"source": s, "reasons": r} for s, r in sorted(self.incomplete.items())],
        }


def _show(value: Any, redact: bool) -> str:
    if redact:
        if isinstance(value, str):
            return f"<str, {len(value)} chars>"
        return f"<{type(value).__name__}>"
    text = json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= 80 else text[:77] + "..."


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def audit(
    catalog: Optional[dict],
    calls: list,
    policy: Optional[Policy] = None,
    *,
    strict: bool = False,
    redact: bool = False,
    agent: str = "",
    catalog_source: str = "",
    logs: int = 1,
    warnings: Optional[list] = None,
    incomplete: Optional[dict] = None,
) -> Report:
    """Judge the calls against the catalog and the policy.

    ``catalog`` maps a tool name to its raw MCP tool object, or is None when no
    catalog is known. Without a catalog the policy must carry a ``grant`` list.
    ``incomplete`` maps a source log name to the reasons its recording is known to be
    incomplete (see ``LogData.completeness``); leave it empty for whole or unknown logs.
    """
    policy = policy or Policy()
    incomplete = {k: list(v) for k, v in (incomplete or {}).items()}
    has_allowlist = policy.grant is not None
    if catalog is None and not has_allowlist:
        raise AuditError(
            "nothing to compare the calls against. Pass --catalog, record with `grantwitness tap` "
            "(it saves the tool list), or give a policy file with a `grant` list."
        )
    warnings = list(warnings or [])
    tools = {name: make_tool(raw) for name, raw in (catalog or {}).items()}

    used: dict = {}
    for call in calls:
        used.setdefault(call.tool, []).append(call)

    names = set(tools) | set(used)
    if catalog is None:
        names |= {g for g in policy.grant or [] if not _GLOB & set(g)}
    for name in names:
        tools.setdefault(name, unknown_tool(name))
    apply_overrides(tools, policy.risk)

    held_word = "granted" if has_allowlist else "offered to the agent"
    total = len(calls)
    findings: list = []
    rows: list = []

    for name in sorted(names):
        tool = tools[name]
        offered = None if catalog is None else name in catalog
        granted = policy.granted(name) if has_allowlist else bool(offered)
        mine = used.get(name, [])
        row = Row(tool, offered, granted, len(mine))
        row.ok = sum(1 for c in mine if c.ok is True)
        row.errors = sum(1 for c in mine if c.ok is False)
        row.last_ts = max((c.ts for c in mine), default="")
        if mine:
            where = ", ".join(c.where for c in mine[:3]) + (" ..." if len(mine) > 3 else "")
            if offered is False:
                row.status = "called, not offered"
                findings.append(
                    Finding(
                        "UNLISTED_CALL",
                        "high",
                        name,
                        f"`{name}` was called {_plural(len(mine), 'time')} and the server does not offer it.",
                        [f"Seen at {where}.", "The catalog is out of date, or the agent made the name up."],
                    )
                )
            elif not granted:
                row.status = "called, not granted"
                findings.append(
                    Finding(
                        "UNGRANTED_CALL",
                        "high",
                        name,
                        f"`{name}` was called {_plural(len(mine), 'time')} and the allowlist does not grant it.",
                        [f"Seen at {where}.", f"Risk: {tool.label()}."],
                    )
                )
            else:
                row.status = "used"
        elif granted and offered is not False:
            if policy.accepts_unused(name):
                row.status = "unused, accepted"
            else:
                row.status = "unused"
                findings.append(
                    Finding(
                        "UNUSED_GRANT",
                        tool.severity,
                        name,
                        f"`{name}` is {held_word} and was never called in {_plural(total, 'call')}.",
                        [f"Risk: {tool.label()}."]
                        + (["A source log is incomplete, so this tool may have been called where the log lost records."] if incomplete else []),
                    )
                )
        elif offered and not granted:
            row.status = "offered, not granted"
            findings.append(
                Finding(
                    "EXPOSED_UNGRANTED",
                    "low" if tool.severity == "low" else "medium",
                    name,
                    f"The server offers `{name}` and the allowlist does not grant it.",
                    [f"Risk: {tool.label()}.", "Nothing called it. Check that the client hides it from the agent."],
                )
            )
        else:
            row.status = "granted, not offered"
        rows.append(row)

    if has_allowlist and catalog is not None:
        for pattern in policy.grant or []:
            if not any(fnmatch.fnmatchcase(name, pattern) for name in catalog):
                findings.append(
                    Finding(
                        "STALE_GRANT",
                        "low",
                        pattern,
                        f"The allowlist grants `{pattern}` and the server offers no such tool.",
                    )
                )

    breaches: dict = {}
    skipped: dict = {}  # (tool, argument, reason) -> [calls]
    checked = 0
    unchecked = 0
    redacted_calls = sum(1 for c in calls if c.redacted)
    if redacted_calls and policy.limits:
        warnings.append(
            f"{_plural(redacted_calls, 'call')} recorded without argument values. Limits were not checked for them."
        )
    for call in calls:
        for pattern, rules_by_arg in policy.limits.items():
            if not fnmatch.fnmatchcase(call.tool, pattern):
                continue
            for argument, rules in rules_by_arg.items():
                if call.redacted:
                    reason = "the value was recorded redacted"
                else:
                    value = _lookup(call.arguments, argument)
                    if value is _MISSING:
                        if set(rules) == {"forbidden"}:
                            checked += 1  # not passed, so the ban holds
                            continue
                        reason = "the argument is not in the recorded call"
                    else:
                        reason = ""
                if reason:
                    unchecked += 1
                    skipped.setdefault((call.tool, argument, reason), []).append(call)
                    continue
                kinds = _check_value(argument, rules, value)
                bad_type = [b for b in kinds if b.rule == "type"]
                if bad_type:
                    unchecked += 1
                    why = f"the value is a {type(value).__name__} and cannot be compared ({bad_type[0].limit})"
                    skipped.setdefault((call.tool, argument, why), []).append(call)
                    continue
                checked += 1
                for breach in kinds:
                    breaches.setdefault((call.tool, breach.argument, breach.rule), []).append((call, breach))
    for (tool_name, argument, _rule), hits in sorted(breaches.items()):
        first = hits[0][1]
        detail = []
        for call, breach in hits[:3]:
            failed = " (the call failed)" if call.ok is False else ""
            detail.append(f"{call.where}  {argument}={_show(breach.value, redact)}{failed}")
        if len(hits) > 3:
            detail.append(f"and {len(hits) - 3} more")
        findings.append(
            Finding(
                "LIMIT_EXCEEDED",
                "high",
                tool_name,
                f"`{tool_name}` was called {_plural(len(hits), 'time')} outside a limit: {first.text()}.",
                detail,
            )
        )
    for (tool_name, argument, reason), hits in sorted(skipped.items()):
        where = ", ".join(c.where for c in hits[:3]) + (" ..." if len(hits) > 3 else "")
        findings.append(
            Finding(
                "LIMIT_UNCHECKABLE",
                "medium",
                tool_name,
                f"A limit on `{argument}` of `{tool_name}` could not be checked for {_plural(len(hits), 'call')}: {reason}.",
                [f"Seen at {where}.", "This is not a pass. Record the arguments and audit again."],
            )
        )

    for source, reasons in sorted(incomplete.items()):
        findings.append(
            Finding(
                "CAPTURE_INCOMPLETE",
                "medium",
                source,
                f"The recording `{source}` is incomplete, so the audit cannot claim to have seen every call.",
                [reason if reason.endswith(".") else f"{reason}." for reason in reasons]
                + ["A tool reported unused may have been called. Record again and audit the whole log."],
            )
        )

    observed: dict = {}
    if not redact:
        for call in calls:
            for key, value in ({} if call.redacted else call.arguments).items():
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    span = observed.setdefault(call.tool, {}).setdefault(key, [value, value])
                    span[0], span[1] = min(span[0], value), max(span[1], value)

    if total == 0:
        findings = [f for f in findings if f.code == "CAPTURE_INCOMPLETE"]
        verdict = INCONCLUSIVE
        headline = "No calls were recorded, so nothing can be said about what the agent uses."
    else:
        for f in findings:
            f.gates = f.code not in ("LIMIT_UNCHECKABLE", "CAPTURE_INCOMPLETE") and (f.severity == "high" or (strict and f.severity == "medium"))
        findings.sort(key=lambda f: (_ORDER[f.severity], CODES.index(f.code), f.tool))
        gating = [f for f in findings if f.gates]
        limit_note = (
            f" {unchecked} of {checked + unchecked} limit checks could not be run."
            if unchecked
            else ""
        )
        if gating:
            verdict = FAIL
            counts: dict = {}
            for f in gating:
                counts[f.code] = counts.get(f.code, 0) + 1
            parts = ", ".join(f"{n} {code}" for code, n in counts.items())
            headline = f"{_plural(len(gating), 'finding')} fail{'s' if len(gating) == 1 else ''} the gate: {parts}."
            headline += limit_note
            if incomplete:
                headline += f" {_plural(len(incomplete), 'recording')} incomplete, so the audit may have missed calls."
        elif unchecked or incomplete:
            verdict = INCONCLUSIVE
            reasons_out = []
            if unchecked:
                reasons_out.append(
                    f"{unchecked} of {checked + unchecked} limit checks could not be run "
                    f"({checked} checked, none broken), so the limits are not shown to hold"
                )
            if incomplete:
                reasons_out.append(
                    f"{_plural(len(incomplete), 'recording')} incomplete, so the audit cannot claim to have seen every call"
                )
            headline = "Not a pass: " + "; ".join(reasons_out) + "."
            rest = sum(1 for f in findings if f.code not in ("LIMIT_UNCHECKABLE", "CAPTURE_INCOMPLETE"))
            if rest:
                headline += f" {_plural(rest, 'other finding')} to review."
        else:
            verdict = PASS
            rest = len(findings)
            headline = "Every call was granted and inside its limits, and no high-risk grant sits unused."
            if rest:
                headline += f" {_plural(rest, 'lower finding')} to review."
        if total < LOW_EVIDENCE:
            warnings.append(
                f"Only {_plural(total, 'call')} in {_plural(logs, 'log')}. "
                '"Never called" means never called in these logs, so audit more runs before removing a grant.'
            )

    summary = {
        "offered": None if catalog is None else len(catalog),
        "held": sum(1 for r in rows if r.granted and r.offered is not False),
        "used": len(used),
        "calls": total,
        "failed_calls": sum(1 for c in calls if c.ok is False),
        "logs": logs,
        "limit_checks": checked,
        "limit_checks_unchecked": unchecked,
        "high": sum(1 for f in findings if f.severity == "high"),
        "medium": sum(1 for f in findings if f.severity == "medium"),
        "low": sum(1 for f in findings if f.severity == "low"),
    }
    return Report(
        agent=agent or policy.agent or "agent",
        verdict=verdict,
        headline=headline,
        findings=findings,
        rows=rows,
        warnings=warnings,
        summary=summary,
        catalog_source=catalog_source,
        has_allowlist=has_allowlist,
        strict=strict,
        policy=policy,
        observed=observed,
        generated_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        incomplete=incomplete,
    )


def _item(name: str) -> str:
    plain = name.replace("_", "").replace("-", "").replace(".", "")
    return name if plain.isalnum() and not name[0].isdigit() else json.dumps(name)


def suggest_policy(report: Report) -> str:
    """A minimal allowlist built from what was actually called. A starting point for review."""
    from . import __version__

    s = report.summary
    out = [
        f"# Suggested by GrantWitness {__version__} from {_plural(s['calls'], 'call')} in {_plural(s['logs'], 'log')}.",
        "# It grants only what was called. Review it before adopting: a tool the agent",
        "# needs once a quarter will not be in a week of logs.",
        f"agent: {_item(report.agent)}",
    ]
    keep = [r for r in report.rows if r.calls and r.status == "used"]
    accepted = [r for r in report.rows if r.status == "unused, accepted"]
    decide = [r for r in report.rows if r.calls and r.status != "used"]
    dropped = [r for r in report.rows if not r.calls and r.status != "unused, accepted"]
    if keep or accepted:
        out.append("grant:")
        for r in keep:
            out.append(f"  - {_item(r.tool.name)}  # {_plural(r.calls, 'call')}")
        for r in accepted:
            out.append(f"  - {_item(r.tool.name)}  # not called, kept by accept_unused")
    else:
        out.append("grant: []")
    if decide:
        out.append("# Called without a grant. Add each one above, or stop the agent calling it:")
        for r in decide:
            out.append(f"#  - {r.tool.name}  ({_plural(r.calls, 'call')}, {r.status})")
    if dropped:
        out.append("# Never called. Left out:")
        for r in dropped:
            out.append(f"#  - {r.tool.name}  ({r.tool.label()})")

    import yaml

    rest = {k: v for k, v in report.policy.to_dict().items() if k in ("limits", "risk", "accept_unused")}
    if rest:
        out.append(yaml.safe_dump(rest, sort_keys=False, default_flow_style=False).rstrip())
    spans = []
    for r in keep:
        for argument, (low, high) in sorted(report.observed.get(r.tool.name, {}).items()):
            spans.append(f"#   {r.tool.name}.{argument}: {low:g} to {high:g}")
    if spans:
        out.append("# Numeric arguments seen in the logs. Use them to choose limits:")
        out.extend(spans)
        if "limits" not in rest:
            out += ["# limits:", "#   some_tool:", "#     some_argument: {max: 100}"]
    return "\n".join(out) + "\n"
