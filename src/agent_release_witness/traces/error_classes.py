# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Classify an errored tool result from a Claude Code transcript.

The classifier looks at the structure of the records first and at the text of
the result second. The result text is read inside this module and is never
returned: callers get a class, a short fixed-vocabulary subtype, the hook's name
when a record or the text names one, and the basis the decision rested on.

Classes (``ErrorClass``):

``hook_block``         a hook stopped the call (a PreToolUse hook blocked it, or a hook reported an error)
``permission_denied``  the permission system or the user denied the call
``harness_rule``       the harness refused the call: bad arguments, an unknown tool, a read-before-edit rule
``user_interrupt``     the user interrupted the run
``tool_failure``       the tool ran and failed on its own
``unknown``            no rule matched. Reported honestly as a share, never folded into another class

Rules, in order (the first that matches wins):

1. ``permissionDecision`` on the result record. ``reject`` from a hook is a ``hook_block``; any other
   ``reject`` (config, user rule, user rejection, safety check) is ``permission_denied``. An ``accept``
   decision followed by an error means the tool itself failed.
2. A ``hook_blocking_error`` attachment whose ``toolUseID`` is this call and whose event is not
   ``Stop``: ``hook_block``, hook named by the script in its command. (In transcripts of Claude Code 2.1.x
   these attachments are written for Stop hooks, which block the end of a turn, not a tool call.)
3. Text patterns (``TEXT_PATTERNS`` below), checked in the order interrupt, hook, permission,
   harness rule, tool failure. The text examined is the first 2,000 characters of the result.
   A ``hook_non_blocking_error`` attachment does not decide the class: it also fires for hooks that
   ran after a tool had already failed.
4. Otherwise ``unknown``.

Hook blocks that carry no structure are recognised from text only by generic shapes: ``blocked by <name> hook``,
a ``<tool_use_error>`` that opens with a kebab-case label and a colon, and the harness wrapper ``hook error``.
A hook that words its refusal some other way is found by passing ``--hook-pattern REGEX`` (group 1 names the hook).
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Optional

HOOK_BLOCK = "hook_block"
PERMISSION = "permission_denied"
HARNESS = "harness_rule"
INTERRUPT = "user_interrupt"
TOOL_FAILURE = "tool_failure"
UNKNOWN = "unknown"
CLASSES = (HOOK_BLOCK, PERMISSION, HARNESS, INTERRUPT, TOOL_FAILURE, UNKNOWN)
CLASS_LABELS = {
    HOOK_BLOCK: "blocked by a hook",
    PERMISSION: "permission denied",
    HARNESS: "harness or validation rule",
    INTERRUPT: "user interrupt",
    TOOL_FAILURE: "the tool's own failure",
    UNKNOWN: "unknown",
}

TEXT_HEAD = 2000


@dataclass(frozen=True)
class Classification:
    error_class: str
    subtype: str
    hook: Optional[str]
    basis: str  # "permissionDecision", "hook attachment", "text" or "none"


_SIBLING = re.compile(r"Sibling tool call errored", re.I)
_INTERRUPT = re.compile(r"Request interrupted by user|^Interrupted: the response", re.I)
_HOOK_BLOCKED_BY = re.compile(r"blocked by ([\w.\-]+) hook", re.I)
_HOOK_ERROR = re.compile(r"hook error", re.I)
# A tool_use_error whose text opens with a kebab-case label and a colon ("some-guard: ...") is how
# many hook scripts name themselves. Harness messages open with a capitalised word, so they do not match.
_HOOK_LABEL = re.compile(r"^<tool_use_error>([a-z][a-z0-9]*(?:-[a-z0-9]+)+):\s")
_PERMISSION = re.compile(
    r"doesn't want to (?:proceed|take this action)|requires? (?:approval|permission)|"
    r"denied by (?:your permission|a built-in)|Claude requested permissions|"
    r"Permission to use|permission denied by|The user rejected|was rejected|"
    r"not allowed to use|contains multiple operations|is blocked\. This path is protected", re.I)
_HARNESS_SUBTYPES = (
    ("unknown_tool", re.compile(r"No such tool available|Error: No such tool", re.I)),
    ("invalid_arguments", re.compile(r"InputValidationError|malformed syntax|<tool_use_error>.*(?:required parameter|Invalid)", re.I | re.S)),
    ("read_before_edit", re.compile(r"File has not been read|File (?:content|has been modified)", re.I)),
    ("edit_no_match", re.compile(r"String to replace|Found \d+ matches", re.I)),
    ("sibling_cancelled", _SIBLING),
    ("size_limit", re.compile(r"File is too large|exceeds maximum allowed", re.I)),
    ("cancelled", re.compile(r"<tool_use_error>Cancelled|Streaming fallback", re.I)),
    ("directory_rule", re.compile(r"changes directory before running a version-control", re.I)),
    ("harness_blocked", re.compile(r"^<tool_use_error>(?:Blocked:|<)", re.I)),
)
_TOOL_FAILURE = re.compile(
    r"^Exit code \d+|timed out|\"success\": ?false|Error:|Traceback|Could not connect|ECONNREFUSED|"
    r"Error POSTing|Error calling tool|is not running|failed|No such file|does not exist|not found|^\{|Cannot|cannot", re.I)

TEXT_PATTERNS = {
    "user_interrupt": _INTERRUPT.pattern,
    "hook_block": [_HOOK_BLOCKED_BY.pattern, _HOOK_LABEL.pattern, _HOOK_ERROR.pattern],
    "permission_denied": _PERMISSION.pattern,
    "harness_rule": {name: rx.pattern for name, rx in _HARNESS_SUBTYPES},
    "tool_failure": _TOOL_FAILURE.pattern,
}


def script_name(command: Optional[str]) -> Optional[str]:
    """The script file name inside a hook command line, or the program name. Never the whole command."""
    if not isinstance(command, str) or not command.strip():
        return None
    found = re.findall(r"([\w.\-]+\.(?:ps1|py|sh|mjs|js|cmd|bat|vbs|exe))\b", command)
    if found:
        return found[-1]
    first = command.strip().split()[0].strip("\"'")
    if first == "command":  # Claude Code's anonymous "command hook N" reference
        return None
    return os.path.basename(first.replace("\\", "/"))[:60] or None


def _hook_from_text(text: str) -> Optional[str]:
    m = _HOOK_BLOCKED_BY.search(text)
    if m:
        return m.group(1)
    m = _HOOK_LABEL.search(text)
    if m:
        return m.group(1)
    m = re.search(r"hook error: \[([^\]]*)\]", text)
    if m:
        named = script_name(m.group(1))
        if named:
            return named
    m = re.match(r"\s*(\w+):([\w.\-]+) hook error", text)
    if m:
        return f"(unnamed: {m.group(1)} on {m.group(2)})"
    return None


def _custom_hook_name(text: str, hook_patterns) -> Optional[str]:
    """The hook name captured by the first user pattern that matches and has a group 1."""
    for rx in hook_patterns:
        m = rx.search(text)
        if m and rx.groups and m.group(1):
            return m.group(1)[:80]
    return None


def classify(text: str, decision: Optional[dict] = None, blocking_hook: Optional[str] = None,
             saw_blocking_attachment: bool = False, saw_nonblocking_attachment: bool = False,
             hook_patterns=()) -> Classification:
    """Classify one errored result. ``text`` is the result text (already cut to its head).

    ``hook_patterns`` are extra compiled regular expressions that mark a result as a hook block when
    the structure does not say so. Group 1, when the pattern has one, names the hook.
    """
    text = (text or "")[:TEXT_HEAD]
    custom = _custom_hook_name(text, hook_patterns)
    if isinstance(decision, dict):
        verdict = decision.get("decision")
        source = decision.get("source")
        if verdict == "reject":
            if source == "hook" or decision.get("reasonType") == "hook":
                return Classification(HOOK_BLOCK, "pre_tool_hook", custom or blocking_hook or _hook_from_text(text),
                                      "permissionDecision")
            return Classification(PERMISSION, _permission_subtype(decision), None, "permissionDecision")
    if saw_blocking_attachment:
        return Classification(HOOK_BLOCK, "pre_tool_hook", custom or blocking_hook or _hook_from_text(text), "hook attachment")
    if _INTERRUPT.search(text) and not _HOOK_BLOCKED_BY.search(text):
        return Classification(INTERRUPT, "user_interrupt", None, "text")
    for rx in hook_patterns:
        if rx.search(text):
            return Classification(HOOK_BLOCK, "pre_tool_hook", custom or _hook_from_text(text), "text (your --hook-pattern)")
    if _HOOK_BLOCKED_BY.search(text) or _HOOK_LABEL.search(text):
        return Classification(HOOK_BLOCK, "pre_tool_hook", _hook_from_text(text), "text")
    if _HOOK_ERROR.search(text):
        return Classification(HOOK_BLOCK, "hook_error", _hook_from_text(text), "text")
    if _PERMISSION.search(text):
        return Classification(PERMISSION, "permission_rule", None, "text")
    for name, rx in _HARNESS_SUBTYPES:
        if rx.search(text):
            return Classification(HARNESS, name, None, "text")
    if _TOOL_FAILURE.search(text):
        return Classification(TOOL_FAILURE, "tool_error", None, "text")
    if isinstance(decision, dict) and decision.get("decision") == "accept":
        return Classification(TOOL_FAILURE, "tool_error", None, "permissionDecision")
    return Classification(UNKNOWN, "unmatched", None, "none")


def _permission_subtype(decision: dict) -> str:
    reason = decision.get("reasonType")
    source = decision.get("source")
    if reason == "safetyCheck":
        return "safety_check"
    if source == "user_reject":
        return "user_rejected"
    if reason in ("rule", "subcommandResults"):
        return "rule"
    return "config"


_REDACT = (
    (re.compile(r"[A-Za-z]:\\[^\s'\"<>|]+"), "<path>"),
    (re.compile(r"(?:/[\w.\-~]+){2,}"), "<path>"),
    (re.compile(r"\b[0-9a-fA-F]{8,}\b"), "<id>"),
    (re.compile(r"\b\d+\b"), "<n>"),
)


def redacted_excerpt(text: str, limit: int = 100) -> str:
    """A short excerpt with paths, long hex ids and numbers replaced. Used only when asked for."""
    cleaned = " ".join((text or "").split())
    for rx, repl in _REDACT:
        cleaned = rx.sub(repl, cleaned)
    return cleaned[:limit]
