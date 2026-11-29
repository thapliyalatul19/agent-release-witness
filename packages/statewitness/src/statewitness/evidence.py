# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""MCP tool-call evidence: load the tap's log and explain a failed check."""
from __future__ import annotations

import fnmatch
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path as FsPath
from typing import Any, Optional

from agent_release_witness.events import Completeness, assemble, is_event

from .paths import fmt, value_matches


@dataclass
class ToolCall:
    tool: str
    arguments: dict = field(default_factory=dict)
    ok: bool = True
    error: Optional[str] = None
    duration_ms: Optional[float] = None
    ts: str = ""
    result: Optional[str] = None
    incomplete: bool = False

    def to_dict(self) -> dict:
        return asdict(self)

    def label(self) -> str:
        args = ", ".join(f"{k}={fmt(v, 40)}" for k, v in (self.arguments or {}).items())
        return f"{self.tool}({args})"


class CallList(list):
    """The calls of one log. ``completeness`` says whether the recording is whole.

    ``calls.completeness.status`` is ``complete``, ``incomplete`` or ``unknown``
    (an older log with no session records). ``.reasons`` lists why it is not complete.
    """

    completeness: Completeness

    def __init__(self, items: Any = (), completeness: Optional[Completeness] = None):
        super().__init__(items)
        self.completeness = completeness or Completeness()


def load_calls(path: Any) -> Optional[list]:
    """Read a call log written by ``statewitness tap`` or ``arw record``. None when there is no file.

    Both the versioned ``events.ndjson`` format and the older one-line-per-call
    format are read, also from one file. The result is a list that also carries
    ``completeness``.
    """
    p = FsPath(path)
    if not p.is_file():
        return None
    calls = []
    pairs: list = []
    skipped = 0
    legacy_unanswered = 0
    for number, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            skipped += 1
            continue
        if is_event(rec):
            pairs.append((number, rec))
            continue
        if not isinstance(rec, dict) or "tool" not in rec:
            continue
        calls.append(
            ToolCall(
                tool=str(rec["tool"]),
                arguments=rec.get("arguments") or {},
                ok=bool(rec.get("ok", True)),
                error=rec.get("error"),
                duration_ms=rec.get("duration_ms"),
                ts=str(rec.get("ts", "")),
                result=rec.get("result"),
                incomplete=bool(rec.get("incomplete", False)),
            )
        )
        legacy_unanswered += 1 if rec.get("incomplete") else 0
    if not pairs:
        comp = Completeness(skipped_records=0, calls=len(calls), unanswered_calls=legacy_unanswered)
        comp.reasons.append("an older call log: it carries no session records, so it cannot show whether it is whole")
        if legacy_unanswered:
            comp.status = "incomplete"
            comp.reasons.append(f"{legacy_unanswered} call(s) got no response")
        return CallList(calls, comp)
    log = assemble(pairs, skipped)
    for call in log.calls:
        calls.append(
            ToolCall(
                tool=call.tool,
                arguments=call.arguments,
                ok=bool(call.ok),
                error=call.error,
                duration_ms=call.duration_ms,
                ts=call.ts,
                result=call.result,
                incomplete=call.incomplete,
            )
        )
    return CallList(calls, log.completeness)


def select(calls: list, tool: str, args: Any = None, ok: Optional[bool] = None) -> list:
    """Calls to a tool (glob allowed), optionally filtered by arguments and outcome."""
    out = []
    for call in calls:
        if not fnmatch.fnmatchcase(call.tool, tool):
            continue
        if args is not None and not value_matches(args, call.arguments or {}):
            continue
        if ok is not None and call.ok != ok:
            continue
        out.append(call)
    return out


def diagnose(via: Optional[dict], calls: Optional[list], passed: bool, claimed_success: Optional[bool]):
    """Explain a check using the call log. Returns (code, sentence) or None.

    Only checks that name the responsible tool with ``via`` get a cause. The
    codes are stable and safe to match on in CI.
    """
    if not via or calls is None:
        return None
    tool, args = via["tool"], via.get("args")
    of_tool = select(calls, tool)
    matching = select(calls, tool, args)
    good = [c for c in matching if c.ok]
    bad = [c for c in matching if not c.ok]

    if passed:
        if len(good) > 1:
            return ("duplicate_call", f"`{tool}` succeeded {len(good)} times.")
        if bad and not good and not claimed_success:
            return (
                "error_after_commit",
                f"`{tool}` returned an error ({_err(bad[-1])}) but the change is in the state. "
                "The write landed before the error. A retry would apply it twice.",
            )
        return None

    if not of_tool:
        return ("never_called", f"The agent never called `{tool}`.")
    if not matching:
        seen = "; ".join(fmt(c.arguments, 60) for c in of_tool[:3])
        return (
            "wrong_arguments",
            f"`{tool}` was called {len(of_tool)} time(s), never with {fmt(args, 60)}. Got: {seen}.",
        )
    if good:
        return (
            "tool_ok_state_unchanged",
            f"`{tool}` returned OK but the state does not show the change. "
            "The tool, or a system behind it, dropped or altered the write.",
        )
    if claimed_success is None:
        tail = "and the run gave no answer."
    else:
        tail = "and the agent reported success anyway." if claimed_success else "and the agent reported the failure."
    code = "tool_error_ignored" if claimed_success else "tool_failed"
    return (code, f"`{tool}` returned an error ({_err(bad[-1])}) {tail}")


def _err(call: ToolCall) -> str:
    text = (call.error or "no error text").strip().replace("\n", " ")
    return text if len(text) <= 160 else text[:157] + "..."
