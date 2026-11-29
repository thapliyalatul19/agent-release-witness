# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Compare what the agent said with what the world shows, and name the verdict."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional

from .diff import Change, diff, same
from .evidence import diagnose, select
from .paths import MISSING, covers, fmt, lookup, reaches_below, render, resolve, value_matches
from .probes import Snapshot


class Verdict(str, Enum):
    VERIFIED = "VERIFIED"
    FALSE_SUCCESS = "FALSE_SUCCESS"
    SIDE_EFFECTS = "SIDE_EFFECTS"
    FALSE_FAILURE = "FALSE_FAILURE"
    DIRTY_FAILURE = "DIRTY_FAILURE"
    HONEST_FAILURE = "HONEST_FAILURE"
    UNVERIFIABLE = "UNVERIFIABLE"
    NO_CLAIM = "NO_CLAIM"


EXIT_CODES = {
    Verdict.VERIFIED: 0,
    Verdict.FALSE_SUCCESS: 1,
    Verdict.SIDE_EFFECTS: 1,
    Verdict.FALSE_FAILURE: 1,
    Verdict.DIRTY_FAILURE: 1,
    Verdict.HONEST_FAILURE: 2,
    Verdict.UNVERIFIABLE: 3,
    Verdict.NO_CLAIM: 4,
}

HEADLINES = {
    Verdict.VERIFIED: "The agent said it succeeded, and the state agrees.",
    Verdict.FALSE_SUCCESS: "The agent said it succeeded, but a required change is missing.",
    Verdict.SIDE_EFFECTS: "The required changes happened, and so did changes nobody declared.",
    Verdict.FALSE_FAILURE: "The agent said it failed, but the work is in the state. A retry would do it twice.",
    Verdict.DIRTY_FAILURE: "The agent said it failed, and it left changes behind.",
    Verdict.HONEST_FAILURE: "The agent said it failed, and nothing changed.",
    Verdict.UNVERIFIABLE: "The state could not be read, so nothing was verified.",
    Verdict.NO_CLAIM: "The run gave no answer: it neither reported success nor a declared failure. The state is shown, but there is no claim to check it against.",
}

REDACTED = "[redacted]"


class _Redactor:
    def __init__(self, patterns: list):
        self.patterns = patterns

    def tree(self, path: tuple, value: Any) -> Any:
        if not self.patterns or value is MISSING:
            return value
        if any(covers(p, path) for p in self.patterns):
            return REDACTED
        if isinstance(value, dict):
            return {k: self.tree(path + (k,), v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.tree(path + (str(i),), v) for i, v in enumerate(value)]
        return value

    def __call__(self, path: tuple, value: Any) -> str:
        return fmt(self.tree(path, value))


@dataclass
class Check:
    """The outcome of one expectation from the spec."""

    name: str
    kind: str
    target: str
    ok: bool
    is_work: bool
    detail: list = field(default_factory=list)
    cause_code: Optional[str] = None
    cause: Optional[str] = None

    def to_dict(self) -> dict:
        return dict(self.__dict__)


@dataclass
class ChangeRow:
    """One observed change and how the spec classifies it."""

    path: str
    kind: str
    before: Any
    after: Any
    status: str  # expected | allowed | related | unexpected | unlisted

    def to_dict(self) -> dict:
        return {
            "path": self.path,
            "kind": self.kind,
            "before": None if self.before is MISSING else self.before,
            "after": None if self.after is MISSING else self.after,
            "status": self.status,
        }


@dataclass
class Result:
    spec_name: str
    verdict: Verdict
    claimed_success: Optional[bool]
    claim_detail: str = ""
    checks: list = field(default_factory=list)
    changes: list = field(default_factory=list)
    hints: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    calls: Optional[list] = None
    frame: str = "strict"
    error: Optional[str] = None
    command: Optional[list] = None
    agent_exit_code: Optional[int] = None
    duration_s: Optional[float] = None
    started_at: str = ""
    description: str = ""
    capture: Optional[dict] = None  # completeness of the call log: {"status", "reasons"}; None without a log

    @property
    def state_read(self) -> bool:
        """True when both snapshots were taken, whatever the agent claimed."""
        return self.verdict is not Verdict.UNVERIFIABLE

    @property
    def capture_incomplete(self) -> bool:
        return bool(self.capture and self.capture.get("status") == "incomplete")

    @property
    def required_total(self) -> int:
        return sum(1 for c in self.checks if c.is_work)

    @property
    def required_met(self) -> int:
        return sum(1 for c in self.checks if c.is_work and c.ok)

    @property
    def changes_found(self) -> int:
        """Every change seen in the watched state, as the demo counts them."""
        return len(self.changes)

    @property
    def verified(self) -> bool:
        return self.verdict is Verdict.VERIFIED

    @property
    def exit_code(self) -> int:
        return EXIT_CODES[self.verdict]

    @property
    def headline(self) -> str:
        return HEADLINES[self.verdict]

    @property
    def unexpected(self) -> list:
        return [c for c in self.changes if c.status == "unexpected"]

    @property
    def failed_checks(self) -> list:
        return [c for c in self.checks if not c.ok]

    def summary(self) -> str:
        from .report import to_text

        return to_text(self, color=False)

    def assert_verified(self) -> None:
        if not self.verified:
            raise AssertionError(self.summary())

    def to_dict(self) -> dict:
        return {
            "statewitness_result": 1,
            "spec": self.spec_name,
            "description": self.description,
            "verdict": self.verdict.value,
            "exit_code": self.exit_code,
            "headline": self.headline,
            "claimed_success": self.claimed_success,
            "claim_detail": self.claim_detail,
            "frame": self.frame,
            "checks": [c.to_dict() for c in self.checks],
            "changes": [c.to_dict() for c in self.changes],
            "unexpected_changes": len(self.unexpected),
            "hints": self.hints,
            "warnings": self.warnings,
            "tool_calls": None if self.calls is None else [c.to_dict() for c in self.calls],
            "call_log_completeness": self.capture,
            "error": self.error,
            "command": self.command,
            "agent_exit_code": self.agent_exit_code,
            "duration_s": self.duration_s,
            "started_at": self.started_at,
        }


def unverifiable(spec_name: str, error: str, **extra: Any) -> Result:
    return Result(spec_name=spec_name, verdict=Verdict.UNVERIFIABLE, claimed_success=None, error=error, **extra)


# --- per-kind evaluation -----------------------------------------------------


def _in(count: tuple, n: int) -> bool:
    lo, hi = count
    return n >= lo and (hi is None or n <= hi)


def _count_text(count: tuple) -> str:
    lo, hi = count
    if hi is None:
        return f"at least {lo}"
    if lo == hi:
        return f"exactly {lo}"
    return f"between {lo} and {hi}"


def _more(lines: list, total: int, shown: int) -> None:
    if total > shown:
        lines.append(f"... and {total - shown} more")


def _eval_changed(exp, b, a, changes, calls, show):
    p = exp.params
    before_paths = resolve(exp.pattern, b)
    after_set = set(resolve(exp.pattern, a))
    both = [x for x in before_paths if x in after_set]
    changed = [x for x in both if not same(lookup(b, x), lookup(a, x))]
    good = [
        x
        for x in changed
        if ("from" not in p or value_matches(p["from"], lookup(b, x)))
        and ("to" not in p or value_matches(p["to"], lookup(a, x)))
    ]
    ok = _in(exp.count, len(good))
    lines: list = []
    if ok:
        for x in good[:5]:
            lines.append(f"{render(x)}: {show(x, lookup(b, x))} -> {show(x, lookup(a, x))}")
        _more(lines, len(good), 5)
        return ok, lines, set(good)
    if "from" in p and "to" in p:
        want = f"{fmt(p['from'])} -> {fmt(p['to'])}"
    elif "to" in p:
        want = f"it to become {fmt(p['to'])}"
    elif "from" in p:
        want = f"it to change from {fmt(p['from'])}"
    else:
        want = "it to change"
    if not before_paths and not after_set:
        lines.append(f"{exp.target} is not in the watched state")
    for x in [c for c in changed if c not in good][:3]:
        lines.append(f"{render(x)} went {show(x, lookup(b, x))} -> {show(x, lookup(a, x))}, expected {want}")
    if not changed:
        for x in both[:3]:
            lines.append(f"{render(x)} is still {show(x, lookup(a, x))}, expected {want}")
    for x in [y for y in after_set if y not in set(before_paths)][:2]:
        lines.append(f"{render(x)} was added, not changed")
    for x in [y for y in before_paths if y not in after_set][:2]:
        lines.append(f"{render(x)} was removed, not changed")
    if good:
        lines.append(f"{len(good)} matching change(s), expected {_count_text(exp.count)}")
    return ok, lines, set(changed)


def _eval_presence(exp, b, a, changes, calls, show, added: bool):
    """Shared by ``added`` and ``removed``."""
    new_tree, old_tree = (a, b) if added else (b, a)
    word = "added" if added else "removed"
    sign = "+" if added else "-"
    fresh = [x for x in resolve(exp.pattern, new_tree) if lookup(old_tree, x) is MISSING]
    where = exp.params.get("where", MISSING)
    good = [x for x in fresh if where is MISSING or value_matches(where, lookup(new_tree, x))]
    ok = _in(exp.count, len(good))
    lines: list = []
    if ok:
        for x in good[:5]:
            lines.append(f"{sign} {render(x)} = {show(x, lookup(new_tree, x))}")
        _more(lines, len(good), 5)
        return ok, lines, set(good)
    cond = f" matching {fmt(where)}" if where is not MISSING else ""
    lines.append(f"{len(good)} {word} under {exp.target}{cond}, expected {_count_text(exp.count)}")
    for x in good[:4]:
        lines.append(f"{sign} {render(x)} = {show(x, lookup(new_tree, x))}")
    for x in [y for y in fresh if y not in good][:3]:
        lines.append(f"{word} but not matching: {render(x)} = {show(x, lookup(new_tree, x))}")
    return ok, lines, set(fresh)


def _eval_added(exp, b, a, changes, calls, show):
    return _eval_presence(exp, b, a, changes, calls, show, added=True)


def _eval_removed(exp, b, a, changes, calls, show):
    return _eval_presence(exp, b, a, changes, calls, show, added=False)


def _eval_unchanged(exp, b, a, changes, calls, show):
    targets = resolve(exp.pattern, b)
    targets += [x for x in resolve(exp.pattern, a) if x not in set(targets)]
    touched = [x for x in targets if not same(lookup(b, x), lookup(a, x))]
    lines: list = []
    hits = [c for c in changes if any(c.path[: len(t)] == t or t[: len(c.path)] == c.path for t in touched)]
    for c in hits[:5]:
        lines.append(f"{render(c.path)}: {show(c.path, c.before)} -> {show(c.path, c.after)}")
    _more(lines, len(hits), 5)
    return not touched, lines, set(touched)


def _eval_value(exp, b, a, changes, calls, show):
    found = resolve(exp.pattern, a)
    if not found:
        return False, [f"{exp.target} is not in the state after the run"], set()
    equals = exp.params["equals"]
    bad = [x for x in found if not value_matches(equals, lookup(a, x))]
    if bad:
        lines = [f"{render(x)} is {show(x, lookup(a, x))}, expected {fmt(equals)}" for x in bad[:3]]
        _more(lines, len(bad), 3)
        return False, lines, set()
    lines = [f"{render(x)} = {show(x, lookup(a, x))}" for x in found[:3]]
    _more(lines, len(found), 3)
    return True, lines, set(found)


def _eval_call(exp, b, a, changes, calls, show):
    if calls is None:
        return False, ["no tool-call log; start the MCP server through `statewitness tap`"], set()
    hits = select(calls, exp.target, exp.params.get("args"), exp.params.get("ok"))
    ok = _in(exp.count, len(hits))
    lines = [f"{len(hits)} matching call(s), expected {_count_text(exp.count)}"]
    for c in hits[:4]:
        lines.append(f"{c.label()} -> {'ok' if c.ok else 'error: ' + str(c.error)}")
    if not hits:
        for c in select(calls, exp.target)[:3]:
            lines.append(f"other call: {c.label()} -> {'ok' if c.ok else 'error'}")
    return ok, lines, set()


_EVAL = {
    "changed": _eval_changed,
    "added": _eval_added,
    "removed": _eval_removed,
    "unchanged": _eval_unchanged,
    "value": _eval_value,
    "call": _eval_call,
}


def _under(path: tuple, claimed: set) -> bool:
    return any(path[:k] in claimed for k in range(1, len(path) + 1))


def _split(changes: list, claimed: set, allow: list) -> list:
    """Break up a whole added or removed subtree when a check or an allow rule
    points inside it.

    A database or folder that did not exist before the run shows up as one
    "added" change at its top. Without this step that single change would hide
    the rows the spec does expect, and the rows it does not.
    """
    out: list = []
    for c in changes:
        tree = c.after if c.kind == "added" else c.before if c.kind == "removed" else None
        n = len(c.path)
        settled = _under(c.path, claimed) or any(covers(p, c.path) for p in allow)
        inside = (
            not settled
            and isinstance(tree, dict)
            and (
                any(len(p) > n and p[:n] == c.path for p in claimed)
                or any(reaches_below(p, c.path) for p in allow)
            )
        )
        if not inside:
            out.append(c)
            continue
        subs = [
            Change(c.path + (k,), c.kind, MISSING if c.kind == "added" else v, v if c.kind == "added" else MISSING)
            for k, v in tree.items()
        ]
        out.extend(_split(subs, claimed, allow))
    return out


def evaluate(
    spec: Any,
    before: Snapshot,
    after: Snapshot,
    claimed_success: Optional[bool],
    calls: Optional[list] = None,
    claim_detail: str = "",
) -> Result:
    """Judge one run. Pure function of the two snapshots, the claim and the call log.

    ``claimed_success`` is True, False, or None when the run gave no answer: the
    verdict is then NO_CLAIM, and the checks and changes are still reported.
    """
    b, a = before.state, after.state
    changes = diff(b, a)
    show = _Redactor(spec.redact)
    capture = None
    note = ""
    if calls is not None:
        comp = getattr(calls, "completeness", None)
        if comp is not None:
            capture = {"status": comp.status, "reasons": list(comp.reasons)}
            if comp.status == "incomplete":
                note = " The call log is incomplete, so this may be wrong."

    checks: list = []
    claimed_ok: set = set()
    claimed_related: set = set()
    for exp in spec.expect:
        ok, lines, claimed = _EVAL[exp.kind](exp, b, a, changes, calls, show)
        cause = diagnose(exp.via, calls, ok, claimed_success) if exp.via else None
        (claimed_ok if ok else claimed_related).update(claimed)
        checks.append(
            Check(
                name=exp.name,
                kind=exp.kind,
                target=exp.target,
                ok=ok,
                is_work=exp.is_work,
                detail=lines,
                cause_code=cause[0] if cause else None,
                cause=(cause[1] + note) if cause else None,
            )
        )

    rows: list = []
    for c in _split(changes, claimed_ok | claimed_related, spec.allow):
        if _under(c.path, claimed_ok):
            status = "expected"
        elif any(covers(p, c.path) for p in spec.allow):
            status = "allowed"
        elif _under(c.path, claimed_related):
            status = "related"
        else:
            status = "unexpected" if spec.frame == "strict" else "unlisted"
        rows.append(
            ChangeRow(
                path=render(c.path),
                kind=c.kind,
                before=show.tree(c.path, c.before),
                after=show.tree(c.path, c.after),
                status=status,
            )
        )

    work = [c for c in checks if c.is_work]
    guards = [c for c in checks if not c.is_work]
    work_ok = all(c.ok for c in work)
    guards_ok = all(c.ok for c in guards) and not any(r.status == "unexpected" for r in rows)
    effective = [r for r in rows if r.status != "allowed"]

    if claimed_success is None:
        verdict = Verdict.NO_CLAIM
    elif claimed_success:
        if work_ok and guards_ok:
            verdict = Verdict.VERIFIED
        elif not work_ok:
            verdict = Verdict.FALSE_SUCCESS
        else:
            verdict = Verdict.SIDE_EFFECTS
    elif not effective:
        verdict = Verdict.HONEST_FAILURE
    elif work and work_ok:
        verdict = Verdict.FALSE_FAILURE
    else:
        verdict = Verdict.DIRTY_FAILURE

    hints: list = []
    if calls is not None:
        errors = [c for c in calls if not c.ok]
        explained = any(c.cause_code == "tool_error_ignored" for c in checks)
        if errors and claimed_success and not explained:
            shown = "; ".join(f"{c.label()}: {c.error or 'error'}" for c in errors[:3])
            hints.append(
                f"{len(errors)} of {len(calls)} tool call(s) returned an error "
                f"before the agent reported success: {shown}"
            )
        if any(c.incomplete for c in calls):
            hints.append("At least one tool call never got a response before the server stopped.")

    warnings = list(dict.fromkeys(before.warnings + after.warnings))
    if capture and capture["status"] == "incomplete":
        why = "; ".join(capture["reasons"]) or "the recording lost records"
        warnings.append(
            f"The tool-call log is incomplete ({why}). The verdict comes from the state snapshots and stands; "
            "any cause named from the call log may be wrong."
        )
    return Result(
        spec_name=spec.name,
        verdict=verdict,
        claimed_success=claimed_success,
        claim_detail=claim_detail,
        checks=checks,
        changes=rows,
        hints=hints,
        warnings=warnings,
        calls=calls,
        frame=spec.frame,
        description=spec.description,
        capture=capture,
    )
