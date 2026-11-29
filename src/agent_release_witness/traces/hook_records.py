# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Hook runs, skill listings and agent-type listings as Claude Code session transcripts record them.

The streaming scanner (``session_scan``) calls the readers in this module when it is asked to collect
hooks or listings. Everything here keeps names, numbers and short fixed labels. A hook's command line,
its stderr and its stdout are read to reach a class label and are then dropped: only the class, the
exit code and a short normalised first line of stderr (kept in memory for a repeat count, never
written to any report) leave this module.

What a transcript records about hooks (Claude Code 2.1.x):

* ``hook_success``, ``hook_cancelled``, ``hook_non_blocking_error`` and ``hook_blocking_error``
  attachments. ``hookEvent`` is the event, ``hookName`` is ``<event>:<tool matcher>`` for tool events
  and the bare event otherwise, ``command`` is the hook command (or the positional label
  ``command hook N``, or missing), ``durationMs`` is the run time.
* a ``stop_hook_summary`` system record per Stop event with one ``hookInfos`` entry per hook that ran
  (``command``, ``durationMs``; a null duration is a run that blocked or errored). The summary lists far
  more runs than the Stop ``hook_success`` attachments, which exist only for runs that produced output.
  Stop runs are therefore taken from the summary and Stop ``hook_success`` attachments are not added.
* ``hook_additional_context`` and ``hook_system_message`` are the output of a run that has its own
  record; they are not runs and are not read here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from .error_classes import script_name
from .model import clean_label

PER_CALL_EVENTS = ("PreToolUse", "PostToolUse", "PostToolUseFailure")
SUMMARY_EVENTS = ("Stop", "SubagentStop")
UNNAMED = "(unnamed"

# Crash classes for a non-blocking hook error.
LAUNCH_FAILURE = "launch_failure"
TIMEOUT = "timeout"
SCRIPT_EXCEPTION = "script_exception"
OTHER = "other"
CRASH_CLASSES = (LAUNCH_FAILURE, TIMEOUT, SCRIPT_EXCEPTION, OTHER)
CRASH_LABELS = {
    LAUNCH_FAILURE: "interpreter or launch failure",
    TIMEOUT: "timeout",
    SCRIPT_EXCEPTION: "script exception",
    OTHER: "other",
}
_LAUNCH_EXIT = {126, 127, 9009}
_LAUNCH_TEXT = re.compile(
    r"error launching|could not be started|failed to run|uv_spawn|not enough (?:memory|quota|storage)|cannot allocate|"
    r"out of memory|is not recognized as|command not found|cannot execute|bad interpreter|cannot fork|"
    r"resource temporarily unavailable|createprocess|spawn \S+ (?:enoent|eacces)", re.I)
_EXCEPTION_TEXT = re.compile(
    r"traceback \(most recent|\bexception\b|parsererror|fullyqualifiederrorid|categoryinfo|\b(?:type|reference|syntax|value|key|"
    r"attribute|name|import|runtime)error\b|unhandled|uncaught|panic:|at line:\d+|cannot convert|cannot bind|cannot index|"
    r"method invocation failed|null-valued expression|exception calling", re.I)
_SIG_PREFIX = re.compile(r"^(?:failed with non-blocking status code|failed to run)\s*:\s*", re.I)
_TIMEOUT_TEXT = re.compile(r"timed out|timeout", re.I)
_SIG_DROP = (
    (re.compile(r"[A-Za-z]:\\[^\s'\"<>|]+"), "<path>"),
    (re.compile(r"(?:/[\w.\-~]+){2,}"), "<path>"),
    (re.compile(r"\b[0-9a-fA-F]{8,}\b"), "<id>"),
    (re.compile(r"\d+"), "<n>"),
)


@dataclass
class HookRun:
    """One hook execution (or, for ``counts_as_run = False``, an outcome of a run another record already counts)."""

    event: str
    tool: Optional[str]  # the tool matcher named in hookName ("PreToolUse:Bash" gives "Bash")
    script: Optional[str]  # script or program name from the command; None when the record names the hook by position only
    outcome: str  # "ok", "cancelled", "error", "blocked", "no_duration"
    duration_ms: Optional[float]
    ts_ns: Optional[int]
    exit_code: Optional[int] = None
    crash_class: Optional[str] = None
    timed_out: bool = False
    timeout_ms: Optional[int] = None
    tool_use_id: Optional[str] = None
    counts_as_run: bool = True
    error_sig: Optional[str] = None  # normalised first stderr line; in-memory only, never reported

    @property
    def label(self) -> str:
        """The name used in reports. A position-only record is labelled by what it does say: event and tool."""
        if self.script:
            return self.script
        return f"{UNNAMED}: {self.event} on {self.tool})" if self.tool else f"{UNNAMED}: {self.event})"


def block_key(name: Optional[str]) -> str:
    """A join key for hook names that ignores case and a script extension (``guard-demo`` equals ``guard-demo.ps1``)."""
    if not name:
        return ""
    base = name.strip().lower()
    return re.sub(r"\.(?:ps1|py|sh|mjs|js|cmd|bat|vbs|exe)$", "", base)


def classify_crash(exit_code: Optional[int], stderr: str, stdout: str = "", timed_out: bool = False) -> str:
    """The crash class of a non-blocking hook error. The text is read here and not returned."""
    if timed_out:
        return TIMEOUT
    if exit_code in _LAUNCH_EXIT:
        return LAUNCH_FAILURE
    if exit_code == 124:
        return TIMEOUT
    # The first message line names the failure; later lines can mention other problems (a long script log). Judge the
    # first non-empty line of stderr (else stdout) on its own, then the whole text.
    first = next((ln for src in (stderr, stdout) for ln in (src or "").splitlines() if ln.strip()), "")
    for text in (first, (stderr or "")[:2000] + "\n" + (stdout or "")[:500]):
        if _LAUNCH_TEXT.search(text):
            return LAUNCH_FAILURE
        if _EXCEPTION_TEXT.search(text):
            return SCRIPT_EXCEPTION
        if _TIMEOUT_TEXT.search(text):
            return TIMEOUT
    return OTHER


def error_signature(stderr: str, stdout: str = "") -> Optional[str]:
    """The first non-empty stderr (else stdout) line with paths, ids and numbers replaced. Kept in memory for repeat counts only."""
    for source in (stderr, stdout):
        for line in (source or "").splitlines():
            line = _SIG_PREFIX.sub("", line.strip())
            if line:
                for rx, repl in _SIG_DROP:
                    line = rx.sub(repl, line)
                return line[:80].lower()
    return None


def _int(value) -> Optional[int]:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _num(value) -> Optional[float]:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0 else None


def _split_hook_name(att: dict) -> Tuple[str, Optional[str]]:
    event = att.get("hookEvent") if isinstance(att.get("hookEvent"), str) else ""
    name = att.get("hookName") if isinstance(att.get("hookName"), str) else ""
    tool = None
    if ":" in name:
        head, _, rest = name.partition(":")
        event = event or head
        tool = clean_label(rest, 120)
    elif not event:
        event = name
    return clean_label(event, 40) or "(unknown event)", tool


def hook_run_from_attachment(att: dict, ts_ns: Optional[int]) -> Optional[HookRun]:
    """A HookRun for a hook_success / hook_cancelled / hook_non_blocking_error / hook_blocking_error attachment, else None."""
    kind = att.get("type")
    if kind not in ("hook_success", "hook_cancelled", "hook_non_blocking_error", "hook_blocking_error"):
        return None
    event, tool = _split_hook_name(att)
    is_summary_event = event in SUMMARY_EVENTS
    if kind == "hook_success" and is_summary_event:
        return None  # the Stop summary carries every Stop run; adding these would count a run twice
    blocking = att.get("blockingError") if isinstance(att.get("blockingError"), dict) else {}
    command = att.get("command") if isinstance(att.get("command"), str) else blocking.get("command")
    script = script_name(command if isinstance(command, str) else None)
    run = HookRun(event=event, tool=tool, script=script, outcome="ok", duration_ms=_num(att.get("durationMs")), ts_ns=ts_ns,
                  exit_code=_int(att.get("exitCode")), tool_use_id=att.get("toolUseID") if isinstance(att.get("toolUseID"), str) else None,
                  counts_as_run=not is_summary_event)
    if kind == "hook_cancelled":
        run.outcome = "cancelled"
        run.timed_out = att.get("timedOut") is True
        run.timeout_ms = _int(att.get("timeoutMs"))
    elif kind == "hook_blocking_error":
        run.outcome = "blocked"
    elif kind == "hook_non_blocking_error":
        run.outcome = "error"
        stderr = att.get("stderr") if isinstance(att.get("stderr"), str) else ""
        stdout = att.get("stdout") if isinstance(att.get("stdout"), str) else ""
        run.crash_class = classify_crash(run.exit_code, stderr, stdout)
        run.error_sig = error_signature(stderr, stdout)
    return run


def hook_runs_from_stop_summary(rec: dict, ts_ns: Optional[int]) -> List[HookRun]:
    """One HookRun per ``hookInfos`` entry of a stop_hook_summary record. A null duration is a run with no duration."""
    infos = rec.get("hookInfos")
    if not isinstance(infos, list):
        return []
    event = "SubagentStop" if rec.get("isSidechain") is True else "Stop"
    runs = []
    for info in infos:
        if not isinstance(info, dict):
            continue
        command = info.get("command")
        duration = _num(info.get("durationMs"))
        runs.append(HookRun(event=event, tool=None, script=script_name(command if isinstance(command, str) else None),
                            outcome="ok" if duration is not None else "no_duration", duration_ms=duration, ts_ns=ts_ns))
    return runs


# ----------------------------------------------------------------------------------------------
# Skill and agent-type listings


@dataclass
class SkillListing:
    """What one ``skill_listing`` attachment offered: names, and the size of each name's line."""

    names: List[str]
    chars_by_name: Dict[str, int]
    total_chars: int
    unattributed_chars: int
    initial: bool


def parse_skill_listing(att: dict) -> Optional[SkillListing]:
    """Names come from the record's ``names`` list. A listing line is ``- name`` or ``- name: description``; a line that
    continues the previous skill's text is charged to that skill. Characters that match no name are reported separately."""
    raw_names = att.get("names")
    content = att.get("content") if isinstance(att.get("content"), str) else ""
    if not isinstance(raw_names, list):
        return None
    names = []
    for n in raw_names:
        label = clean_label(n, 120)
        if label:
            names.append(label)
    known = set(names)
    chars: Dict[str, int] = {}
    unattributed = 0
    current: Optional[str] = None
    for line in content.split("\n"):
        size = len(line) + 1
        if line.startswith("- "):
            rest = line[2:]
            name = rest.split(": ", 1)[0] if ": " in rest else rest.rstrip(":")
            if name in known:
                current = name
                chars[name] = chars.get(name, 0) + size
                continue
            current = None
        elif current is not None and line.strip():
            chars[current] += size
            continue
        unattributed += size
    return SkillListing(names=names, chars_by_name=chars, total_chars=len(content), unattributed_chars=unattributed,
                        initial=att.get("isInitial") is True)


@dataclass
class AgentListing:
    added: List[str]
    builtin: List[str]
    removed: List[str]
    chars_by_type: Dict[str, int]
    total_chars: int
    initial: bool


def parse_agent_listing(att: dict) -> Optional[AgentListing]:
    """``addedTypes`` is the full list of offered types; ``builtInTypes`` is a subset of it (checked on real transcripts)."""
    def labels(key):
        value = att.get(key)
        out = []
        for item in value if isinstance(value, list) else []:
            label = clean_label(item, 120)
            if label:
                out.append(label)
        return out

    added, builtin, removed = labels("addedTypes"), labels("builtInTypes"), labels("removedTypes")
    lines = att.get("addedLines") if isinstance(att.get("addedLines"), list) else []
    sizes: Dict[str, int] = {}
    total = 0
    for line in lines:
        if isinstance(line, str):
            total += len(line) + 1
    if len(lines) == len(att.get("addedTypes") or []):
        for name, line in zip(att.get("addedTypes") or [], lines):
            label = clean_label(name, 120)
            if label and isinstance(line, str):
                sizes[label] = len(line) + 1
    return AgentListing(added=added, builtin=builtin, removed=removed, chars_by_type=sizes, total_chars=total,
                        initial=att.get("isInitial") is True)
