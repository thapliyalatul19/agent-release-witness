# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""A streaming scan of Claude Code session transcripts, for surveys over many files.

``read_session`` (in ``claude_code.py``) builds one neutral RunRecord and reads a
whole file into memory. This module is for the other job: a folder of thousands
of transcripts, a few gigabytes in all. It reads each file line by line in binary,
parses only the lines that carry what it needs, keeps one small summary per file
and lets the file go. Memory is bounded by the largest single line plus the
summary of one file.

What one file summary (``FileScan``) holds:

* the tools the agent was offered: the request's tool list (``api-request-shape``
  records, eager tools with their schema size), ``deferred_tools_record`` and
  ``deferred_tools_delta`` attachments (deferred tools, listed by name). A file
  with none of these has ``offered_known = False``: a missing measurement, not an
  empty list.
* every ``tool_use`` call (name, time, line, model message, outcome), classified
  when it errored (see ``error_classes``), with the retry that followed it.
* stop-hook blocks and the size of the model call each one forced.

Tool arguments are read to compare a call with its retry. They are never kept
after the file is finished and never appear in a summary.

Three opt-in collections (off by default, so other readers pay nothing for them):

* ``collect_hooks``: every hook run the transcript records (see ``hook_records``), with event, tool matcher,
  script name, outcome and duration.
* ``collect_listings``: the skill listing and agent-type listing offered at start, and the slash commands
  the user typed (only names that matter to a report are kept by its caller).
* ``collect_guard``: for each tool call a hook blocked, how the agent reacted (see ``guard_follow``).

Sub-agent files (``<session-id>/subagents/*.jsonl``) are separate files. They are
attributed to the parent session by the folder name. An older build that wrote
sidechain records into the session file itself is read as part of that file.
"""

from __future__ import annotations

import difflib
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Set, Tuple

from .error_classes import HOOK_BLOCK, TEXT_HEAD, Classification, classify, script_name
from .guard_follow import CallFeatures, GuardFollow, call_features, classify_follow
from .hook_records import (AgentListing, HookRun, SkillListing, hook_run_from_attachment, hook_runs_from_stop_summary,
                           parse_agent_listing, parse_skill_listing)
from .model import clean_label, iso_to_ns

SIMILARITY_THRESHOLD = 0.8
INPUT_KEEP = 2000
MAX_LINE_PARSE = 40 * 1024 * 1024

_SHAPE_HASH = re.compile(rb'"shapeHash":"([0-9a-fA-F]+)"')
_COMMAND_NAME = re.compile(r"<command-name>\s*/?([^<\s]{1,80})\s*</command-name>")
AGENT_TOOLS = ("Agent", "Task")
_TS = re.compile(rb'"timestamp":"(\d{4}-\d\d-\d\dT[0-9:.]+Z?)"')


@dataclass
class OfferedTool:
    name: str
    source: str  # "request_tool_list", "deferred_record", "deferred_delta"
    eager: bool
    schema_chars: Optional[int] = None
    listing_chars: Optional[int] = None


@dataclass
class Retry:
    """How the next call related to an errored call."""

    relation: str  # "identical", "close_variant", "different", "no_next_call"
    same_tool: bool = False
    similarity: Optional[float] = None
    gap_s: Optional[float] = None
    same_message: bool = False  # the next call was issued in the same model message, before the result was seen


@dataclass
class ScannedCall:
    tool_id: str
    name: Optional[str]
    ts_ns: Optional[int]
    line: int
    message_id: Optional[str]
    result_line: Optional[int] = None
    result_ns: Optional[int] = None
    is_error: Optional[bool] = None
    classification: Optional[Classification] = None
    excerpt: Optional[str] = None  # only when asked for; redacted
    after_result: Optional[Retry] = None  # the next call issued after this call's result was returned
    next_any: Optional[Retry] = None  # the next call in file order, siblings of the same message included
    never_offered: bool = False
    offer_checkable: bool = False  # the file's tool lists can say whether this name was offered
    next_after_id: Optional[str] = None  # tool id of the call that followed this call's result
    label: Optional[str] = None  # a Skill call's skill name; an Agent or Task call's agent type ("(not named)" when absent)
    guard: Optional[GuardFollow] = None  # collect_guard: how the agent reacted to a hook block of this call
    _input: Optional[str] = field(default=None, repr=False)
    _feat: Optional[CallFeatures] = field(default=None, repr=False)


@dataclass
class StopHookBlock:
    """One Stop-hook blocking error: a hook refused to let the turn end and the agent was sent back to work.

    ``followup_input_tokens`` is set on the first block of each stop event only (several hooks can block the
    same stop; they force one follow-up call between them).
    """

    line: int
    ts_ns: Optional[int]
    hook: Optional[str]
    hooks_run: int
    followup_input_tokens: Optional[int] = None  # input + cache read + cache write of the next model message


@dataclass
class FileScan:
    path: str
    file_name: str
    project: str
    session_id: Optional[str]
    parent_session_id: Optional[str]
    is_subagent_file: bool
    agent_id: Optional[str]
    parent_file_present: Optional[bool]
    entrypoint: Optional[str] = None
    first_ns: Optional[int] = None
    last_ns: Optional[int] = None
    offered: Dict[str, OfferedTool] = field(default_factory=dict)
    offered_known: bool = False
    request_list_known: bool = False  # an api-request-shape record gave the full (eager) tool list
    calls: List[ScannedCall] = field(default_factory=list)
    stop_hooks: List[StopHookBlock] = field(default_factory=list)
    stop_hook_summaries: int = 0
    stop_hook_error_events: int = 0
    unreadable_lines: int = 0
    duplicate_calls_skipped: int = 0
    is_session: bool = True
    outside_window: bool = False  # the file's records all lie before --since or start after --until
    label: str = ""  # how provenance names this file: the base name, or "subagents/<name>" for a sub-agent file
    notes: List[str] = field(default_factory=list)
    hook_runs: List[HookRun] = field(default_factory=list)  # collect_hooks
    skill_listings: List[SkillListing] = field(default_factory=list)  # collect_listings
    agent_listings: List[AgentListing] = field(default_factory=list)  # collect_listings
    slash_commands: List[str] = field(default_factory=list)  # collect_listings: names typed as /name in the window

    @property
    def unit_session(self) -> str:
        return self.parent_session_id or self.session_id or self.file_name


def project_and_parent(path: Path) -> Tuple[str, Optional[str], bool, Optional[bool]]:
    """``(project folder name, parent session id from the path, is a sub-agent file, parent file exists)``."""
    parts = path.parts
    if "subagents" in parts[:-1]:
        i = len(parts) - 2 - list(reversed(parts[:-1])).index("subagents")
        if i >= 1:
            session_dir = Path(*parts[:i])
            parent = session_dir.name
            project = session_dir.parent.name
            return project, parent, True, (session_dir.parent / (parent + ".jsonl")).is_file()
    return path.parent.name, None, False, None


def iter_session_paths(inputs, include_subagents: bool = True, since_ns: Optional[int] = None) -> Iterator[Path]:
    """Every ``.jsonl`` under the given files and folders, sub-agent files included, in a stable order.

    A single session file also brings its own ``<id>/subagents`` folder. Files below a
    ``tool-results`` folder are never read. A file last written before ``since_ns`` is skipped
    without being opened.
    """
    seen: Set[str] = set()

    def keep(p: Path) -> bool:
        key = os.path.normcase(os.path.abspath(p))
        if key in seen:
            return False
        if since_ns is not None:
            try:
                if os.stat(p).st_mtime_ns < since_ns:
                    return False
            except OSError:
                return False
        seen.add(key)
        return True

    for original in inputs:
        root = Path(original)
        if root.is_file():
            if root.suffix.lower() == ".jsonl" and keep(root):
                yield root
            if include_subagents:
                sub = root.with_suffix("") / "subagents"
                if sub.is_dir():
                    for p in sorted(sub.rglob("*.jsonl")):
                        if keep(p):
                            yield p
            continue
        if not root.is_dir():
            raise FileNotFoundError("A transcript input file or folder is unavailable.")
        for directory, subdirs, names in os.walk(root, followlinks=False):
            subdirs[:] = sorted(d for d in subdirs if d != "tool-results")
            in_sub = "subagents" in Path(directory).relative_to(root).parts
            if in_sub and not include_subagents:
                continue
            for name in sorted(names):
                if name.lower().endswith(".jsonl"):
                    p = Path(directory) / name
                    if keep(p):
                        yield p


def _text_of(content) -> str:
    if isinstance(content, str):
        return content[:TEXT_HEAD]
    if isinstance(content, list):
        out, size = [], 0
        for block in content:
            piece = block.get("text") if isinstance(block, dict) else None
            if isinstance(piece, str):
                out.append(piece[: TEXT_HEAD - size])
                size += len(out[-1])
                if size >= TEXT_HEAD:
                    break
        return "\n".join(out)
    return ""


def _usage_total(usage) -> Optional[int]:
    if not isinstance(usage, dict):
        return None
    parts = [usage.get(k) for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")]
    nums = [p for p in parts if isinstance(p, int) and not isinstance(p, bool) and p >= 0]
    return sum(nums) if nums else None


def _compact_input(value) -> str:
    try:
        return json.dumps(value, sort_keys=True, ensure_ascii=False)[:INPUT_KEEP]
    except (TypeError, ValueError):
        return ""


def _relation(call: ScannedCall, nxt: ScannedCall, gap_from: Optional[int]) -> Retry:
    same = nxt.name is not None and nxt.name == call.name
    sim = None
    if same:
        a, b = call._input or "", nxt._input or ""
        if a == b:
            relation, sim = "identical", 1.0
        else:
            sim = round(difflib.SequenceMatcher(None, a, b, autojunk=False).ratio(), 3)
            relation = "close_variant" if sim >= SIMILARITY_THRESHOLD else "different"
    else:
        relation = "different"
    gap = None
    if gap_from is not None and nxt.ts_ns is not None and nxt.ts_ns >= gap_from:
        gap = (nxt.ts_ns - gap_from) / 1e9
    return Retry(relation=relation, same_tool=same, similarity=sim, gap_s=gap,
                 same_message=bool(call.message_id and call.message_id == nxt.message_id))


def scan_session_file(path, since_ns: Optional[int] = None, until_ns: Optional[int] = None,
                      seen_ids: Optional[Set[str]] = None, with_excerpts: bool = False, hook_patterns=(),
                      collect_hooks: bool = False, collect_listings: bool = False, collect_guard: bool = False) -> FileScan:
    """Stream one transcript file into a FileScan.

    Calls are kept only when their own timestamp lies in ``[since_ns, until_ns)``. A file whose first
    record is already past ``until_ns`` is not read further. ``seen_ids`` (shared across files) drops a
    ``tool_use`` id that an earlier file already produced, which happens when a resumed session copies history.
    """
    path = Path(path)
    project, parent, is_sub, parent_present = project_and_parent(path)
    scan = FileScan(path=str(path), file_name=path.name, label=path.name, project=project, session_id=None,
                    parent_session_id=parent, is_subagent_file=is_sub,
                    agent_id=clean_label(path.stem, 40) if is_sub else None, parent_file_present=parent_present)
    shapes_seen: Set[bytes] = set()
    calls: Dict[str, ScannedCall] = {}
    order: List[str] = []
    results: Dict[str, tuple] = {}
    block_attach: Dict[str, Optional[str]] = {}
    nonblock_attach: Dict[str, Optional[str]] = {}
    pending_stop: List[StopHookBlock] = []
    line_no = 0
    deferred_removed: Set[str] = set()
    try:
        stream = open(path, "rb")
    except OSError:
        scan.notes.append("the file could not be opened")
        scan.is_session = False
        return scan
    with stream:
        spaced = False
        for raw in stream:
            line_no += 1
            if line_no == 1:
                # Claude Code writes compact JSON, which the byte prefilters below match. A file with spaces after
                # the colons is still read: the prefilters then look at a squeezed copy (the parse uses the original).
                spaced = b'": ' in raw[:300]
            probe = raw.replace(b'": ', b'":').replace(b', "', b',"') if spaced else raw
            if probe.startswith(b'{"type":"api-request'):
                if probe.startswith(b'{"type":"api-request-shape"'):
                    m = _SHAPE_HASH.search(probe[:400])
                    key = m.group(1) if m else None
                    if key is None or key not in shapes_seen:
                        if key is not None:
                            shapes_seen.add(key)
                        _take_shape(raw, scan)
                continue
            head = probe[:700]
            att = b'"attachment":{"type":"' in head
            is_attachment_of_interest = att and (
                b'"attachment":{"type":"deferred_tools_' in head or b'"attachment":{"type":"hook_blocking_error"' in head
                or b'"attachment":{"type":"hook_non_blocking_error"' in head
                or (collect_hooks and (b'"attachment":{"type":"hook_success"' in head or b'"attachment":{"type":"hook_cancelled"' in head))
                or (collect_listings and (b'"attachment":{"type":"skill_listing"' in head
                                          or b'"attachment":{"type":"agent_listing_delta"' in head)))
            has_use = b'"tool_use"' in probe
            has_result = b'"tool_result"' in probe
            is_stop = b'"subtype":"stop_hook_summary"' in probe
            is_command = collect_listings and b"<command-name>" in probe
            want = is_attachment_of_interest or has_use or has_result or is_stop or is_command or bool(pending_stop)
            # first and last record times, cheap
            tm = _TS.search(probe, max(0, len(probe) - 400)) or (_TS.search(probe) if len(probe) < 4000 else None)
            if tm:
                ts_guess = iso_to_ns(tm.group(1).decode("ascii"))
                if ts_guess is not None:
                    if scan.first_ns is None:
                        scan.first_ns = ts_guess
                        if until_ns is not None and ts_guess >= until_ns:
                            scan.notes.append("starts after the window; not read further")
                            break
                    scan.last_ns = ts_guess
            if scan.session_id is None and probe.startswith(b'{"') and b'"sessionId":"' in probe[:1500]:
                m = re.search(rb'"sessionId":"([\w\-]{4,80})"', probe[:1500])
                if m:
                    scan.session_id = m.group(1).decode("ascii")
            if not want or len(raw) > MAX_LINE_PARSE:
                continue
            try:
                rec = json.loads(raw)
            except (ValueError, RecursionError):
                scan.unreadable_lines += 1
                continue
            if not isinstance(rec, dict):
                continue
            if scan.entrypoint is None and isinstance(rec.get("entrypoint"), str):
                scan.entrypoint = clean_label(rec["entrypoint"], 30)
            rtype = rec.get("type")
            ts = iso_to_ns(rec.get("timestamp"))
            if rtype == "attachment":
                _take_collected(rec.get("attachment"), ts, scan, since_ns, until_ns, collect_hooks, collect_listings)
                stop_block = _take_attachment(rec, scan, block_attach, nonblock_attach, deferred_removed)
                if stop_block is not None and _in_window(ts, since_ns, until_ns):
                    stop_block.line, stop_block.ts_ns = line_no, ts
                    scan.stop_hooks.append(stop_block)
                    pending_stop.append(stop_block)
            elif rtype == "system":
                if rec.get("subtype") == "stop_hook_summary":
                    scan.stop_hook_summaries += 1
                    if isinstance(rec.get("hookErrors"), list) and rec["hookErrors"] and _in_window(ts, since_ns, until_ns):
                        scan.stop_hook_error_events += 1
                    if collect_hooks and _in_window(ts, since_ns, until_ns):
                        scan.hook_runs.extend(hook_runs_from_stop_summary(rec, ts))
            elif rtype == "assistant":
                message = rec.get("message") if isinstance(rec.get("message"), dict) else {}
                if pending_stop and message.get("model") != "<synthetic>":
                    pending_stop[0].followup_input_tokens = _usage_total(message.get("usage"))
                    pending_stop = []
                content = message.get("content")
                if isinstance(content, list):
                    mid = message.get("id") if isinstance(message.get("id"), str) else rec.get("requestId")
                    for block in content:
                        if not (isinstance(block, dict) and block.get("type") == "tool_use"):
                            continue
                        tid = block.get("id")
                        if not isinstance(tid, str) or not tid or tid in calls:
                            continue
                        if not _in_window(ts, since_ns, until_ns):
                            continue
                        if seen_ids is not None:
                            if tid in seen_ids:
                                scan.duplicate_calls_skipped += 1
                                continue
                            seen_ids.add(tid)
                        call = ScannedCall(tool_id=tid, name=clean_label(block.get("name"), 120), ts_ns=ts,
                                           line=line_no, message_id=mid if isinstance(mid, str) else None)
                        call._input = _compact_input(block.get("input"))
                        raw_input = block.get("input") if isinstance(block.get("input"), dict) else {}
                        if call.name == "Skill":
                            call.label = clean_label(raw_input.get("skill"), 120)
                        elif call.name in AGENT_TOOLS:
                            call.label = clean_label(raw_input.get("subagent_type"), 120) or "(not named)"
                        if collect_guard:
                            call._feat = call_features(call.name, raw_input, call._input)
                        calls[tid] = call
                        order.append(tid)
            elif rtype == "user":
                content = (rec.get("message") or {}).get("content") if isinstance(rec.get("message"), dict) else None
                if is_command and not rec.get("isMeta") and _in_window(ts, since_ns, until_ns) and not (
                        isinstance(content, list) and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content)):
                    found = _COMMAND_NAME.search(_text_of(content))
                    if found:
                        scan.slash_commands.append(clean_label(found.group(1), 80) or "")
                if isinstance(content, list):
                    decision = rec.get("permissionDecision") if isinstance(rec.get("permissionDecision"), dict) else None
                    for block in content:
                        if isinstance(block, dict) and block.get("type") == "tool_result":
                            tid = block.get("tool_use_id")
                            if isinstance(tid, str) and tid not in results:
                                flag = block.get("is_error")
                                text = _text_of(block.get("content")) if flag is True else ""
                                results[tid] = (ts, flag if isinstance(flag, bool) else None, line_no, text, decision)
    _finish(scan, calls, order, results, block_attach, nonblock_attach, deferred_removed, with_excerpts, since_ns, until_ns, hook_patterns)
    return scan


def _take_collected(att, ts, scan: FileScan, since_ns, until_ns, collect_hooks: bool, collect_listings: bool) -> None:
    """Fold the opt-in attachment kinds (hook runs, skill and agent listings) into the scan."""
    if not isinstance(att, dict):
        return
    kind = att.get("type")
    if not isinstance(kind, str):
        return
    if collect_hooks and kind.startswith("hook_") and _in_window(ts, since_ns, until_ns):
        run = hook_run_from_attachment(att, ts)
        if run is not None:
            scan.hook_runs.append(run)
    elif collect_listings and kind == "skill_listing":
        listing = parse_skill_listing(att)
        if listing is not None:
            scan.skill_listings.append(listing)
    elif collect_listings and kind == "agent_listing_delta":
        listing = parse_agent_listing(att)
        if listing is not None:
            scan.agent_listings.append(listing)


def _in_window(ts: Optional[int], since_ns: Optional[int], until_ns: Optional[int]) -> bool:
    if ts is None:
        return since_ns is None and until_ns is None
    return (since_ns is None or ts >= since_ns) and (until_ns is None or ts < until_ns)


def _take_shape(raw: bytes, scan: FileScan) -> None:
    try:
        rec = json.loads(raw)
    except (ValueError, RecursionError):
        scan.unreadable_lines += 1
        return
    shape = rec.get("shape") if isinstance(rec, dict) else None
    tools = shape.get("tools") if isinstance(shape, dict) else None
    if not isinstance(tools, list):
        return
    scan.offered_known = True
    scan.request_list_known = True
    for tool in tools:
        name = clean_label(tool.get("name"), 120) if isinstance(tool, dict) else None
        if not name:
            continue
        deferred = bool(tool.get("defer_loading"))
        size = len(json.dumps(tool, ensure_ascii=False))
        scan.offered[name] = OfferedTool(name, "request_tool_list", eager=not deferred,
                                         schema_chars=size, listing_chars=None)


def _take_attachment(rec, scan: FileScan, block_attach, nonblock_attach, removed: Set[str]) -> Optional[StopHookBlock]:
    """Fold one attachment into the scan. Returns a StopHookBlock when it is a Stop-hook blocking error."""
    att = rec.get("attachment")
    if not isinstance(att, dict):
        return None
    kind = att.get("type")
    if kind == "deferred_tools_record":
        scan.offered_known = True
        for entry in att.get("entries") or []:
            name = clean_label(entry.get("name"), 120) if isinstance(entry, dict) else None
            if not name:
                continue
            prior = scan.offered.get(name)
            size = len(json.dumps(entry, ensure_ascii=False))
            if prior is None:
                scan.offered[name] = OfferedTool(name, "deferred_record", eager=not entry.get("defer_loading", True),
                                                 schema_chars=size)
            elif prior.schema_chars is None:
                prior.schema_chars = size
    elif kind == "deferred_tools_delta":
        scan.offered_known = True
        names = att.get("addedNames") if isinstance(att.get("addedNames"), list) else []
        lines = att.get("addedLines") if isinstance(att.get("addedLines"), list) else []
        for i, raw_name in enumerate(names):
            name = clean_label(raw_name, 120)
            if not name:
                continue
            removed.discard(name)
            listing = len(lines[i]) + 1 if len(lines) == len(names) and isinstance(lines[i], str) else None
            prior = scan.offered.get(name)
            if prior is None:
                scan.offered[name] = OfferedTool(name, "deferred_delta", eager=False, listing_chars=listing)
            elif prior.listing_chars is None:
                prior.listing_chars = listing
        for key in ("removedNames",):
            for raw_name in att.get(key) or []:
                name = clean_label(raw_name, 120)
                if name:
                    removed.add(name)
        for item in att.get("surfacedDefinitions") or []:
            if isinstance(item, dict) and isinstance(item.get("name"), str):
                prior = scan.offered.get(item["name"])
                if prior is not None and prior.schema_chars is None:
                    prior.schema_chars = len(json.dumps(item.get("definition"), ensure_ascii=False))
    elif kind in ("hook_blocking_error", "hook_non_blocking_error"):
        tid = att.get("toolUseID")
        if kind == "hook_blocking_error" and att.get("hookEvent") in ("Stop", "SubagentStop"):
            err = att.get("blockingError")
            return StopHookBlock(line=0, ts_ns=None, hook=script_name(err.get("command") if isinstance(err, dict) else None),
                                 hooks_run=0)
        if not isinstance(tid, str):
            return None
        err = att.get("blockingError") if kind == "hook_blocking_error" else att
        command = err.get("command") if isinstance(err, dict) else None
        target = block_attach if kind == "hook_blocking_error" else nonblock_attach
        target.setdefault(tid, script_name(command))
    return None


def _finish(scan, calls, order, results, block_attach, nonblock_attach, removed, with_excerpts, since_ns=None, until_ns=None, hook_patterns=()) -> None:
    from .error_classes import redacted_excerpt

    for name in removed:
        scan.offered.pop(name, None)
    flat = [calls[t] for t in order]
    for call in flat:
        res = results.get(call.tool_id)
        if res is not None:
            r_ts, flag, r_line, text, decision = res
            call.result_line, call.result_ns, call.is_error = r_line, r_ts, flag
            if flag is True:
                tid = call.tool_id
                call.classification = classify(
                    text, decision, block_attach.get(tid) or nonblock_attach.get(tid),
                    saw_blocking_attachment=tid in block_attach, saw_nonblocking_attachment=tid in nonblock_attach,
                    hook_patterns=hook_patterns)
                if with_excerpts:
                    call.excerpt = redacted_excerpt(text)
        if call.name and (scan.request_list_known or (scan.offered_known and call.name.startswith("mcp__"))):
            call.offer_checkable = True
            call.never_offered = call.name not in scan.offered
    for i, call in enumerate(flat):
        if call.is_error is not True:
            continue
        if i + 1 < len(flat):
            call.next_any = _relation(call, flat[i + 1], call.ts_ns)
        else:
            call.next_any = Retry("no_next_call")
        nxt = None
        if call.result_line is not None:
            for other in flat[i + 1:]:
                if other.line > call.result_line:
                    nxt = other
                    break
        call.after_result = _relation(call, nxt, call.result_ns) if nxt is not None else Retry("no_next_call")
        call.next_after_id = nxt.tool_id if nxt is not None else None
    for i, call in enumerate(flat):
        cl = call.classification
        if call._feat is not None and call.is_error is True and cl is not None and cl.error_class == HOOK_BLOCK \
                and call.result_line is not None:
            later = [o for o in flat[i + 1:] if o.line > call.result_line]
            items = [{"features": o._feat, "ts_ns": o.ts_ns, "is_error": o.is_error, "has_result": o.result_line is not None,
                      "blocked": bool(o.classification and o.classification.error_class == HOOK_BLOCK)}
                     for o in later[:3] if o._feat is not None]
            call.guard = classify_follow(call._feat, call.result_ns, items, record_continues=bool(later))
    for call in flat:
        call._input = None
        call._feat = None
    scan.calls = flat
    if until_ns is not None and scan.first_ns is not None and scan.first_ns >= until_ns:
        scan.outside_window = True
    if since_ns is not None and scan.last_ns is not None and scan.last_ns < since_ns and not flat:
        scan.outside_window = True
    if scan.session_id is None and not flat and not scan.offered_known and scan.first_ns is None:
        scan.is_session = False


def scan_session_with_subagents(path, since_ns: Optional[int] = None, until_ns: Optional[int] = None,
                                include_subagents: bool = True, with_excerpts: bool = False,
                                hook_patterns=(), collect_hooks: bool = False, collect_listings: bool = False,
                                collect_guard: bool = False) -> List[FileScan]:
    """Scan one session file and its own sub-agent files. Each scan's ``label`` matches ``claude_code.read_session``."""
    path = Path(path)
    flags = dict(collect_hooks=collect_hooks, collect_listings=collect_listings, collect_guard=collect_guard)
    main = scan_session_file(path, since_ns, until_ns, with_excerpts=with_excerpts, hook_patterns=hook_patterns, **flags)
    scans = [main]
    sub_root = path.with_suffix("") / "subagents"
    if include_subagents and sub_root.is_dir():
        for sub in sorted(sub_root.rglob("*.jsonl")):
            found = scan_session_file(sub, since_ns, until_ns, with_excerpts=with_excerpts, hook_patterns=hook_patterns, **flags)
            if found.is_session and (found.calls or found.offered_known):
                found.label = "subagents/" + sub.relative_to(sub_root).as_posix()
                scans.append(found)
    return scans


def retry_chains(scan: FileScan) -> List[dict]:
    """Chains of 2 or more attempts: an errored call, then the same tool again with the same or a close input.

    ``outcome`` is how the last attempt ended: ``ok``, ``error`` or ``unknown`` (no result recorded).
    """
    by_id = {c.tool_id: c for c in scan.calls}
    starts_inside = set()
    for c in scan.calls:
        r = c.after_result
        if c.is_error is True and r is not None and r.same_tool and r.relation in ("identical", "close_variant")                 and c.next_after_id in by_id:
            starts_inside.add(c.next_after_id)
    chains = []
    for c in scan.calls:
        r = c.after_result
        if c.tool_id in starts_inside or c.is_error is not True or r is None or not r.same_tool                 or r.relation not in ("identical", "close_variant"):
            continue
        members, current, seen = [c], c, {c.tool_id}
        while current.is_error is True and current.after_result is not None                 and current.after_result.same_tool and current.after_result.relation in ("identical", "close_variant"):
            nxt = by_id.get(current.next_after_id or "")
            if nxt is None or nxt.tool_id in seen:
                break
            members.append(nxt)
            seen.add(nxt.tool_id)
            current = nxt
        last = members[-1]
        outcome = "unknown" if last.is_error is None else ("error" if last.is_error else "ok")
        chains.append({"tool": c.name, "attempts": len(members), "first_class": c.classification.error_class
                       if c.classification else None, "outcome": outcome, "first_line": members[0].line,
                       "last_line": last.line, "tool_ids": [m.tool_id for m in members]})
    return chains


def window_bounds(since: Optional[str], until: Optional[str]) -> Tuple[Optional[int], Optional[int]]:
    """``--since`` / ``--until`` text to ``[start_ns, end_ns)``. A bare date is a UTC day; ``--until`` is inclusive.

    ``2026-11-12`` as ``since`` is 00:00 UTC that day. ``2026-11-18`` as ``until`` ends at the end of that
    day. A full ISO date-time is used exactly. Raises ValueError with a plain message.
    """
    def one(text: Optional[str], end_of_day: bool) -> Optional[int]:
        if text is None or text == "":
            return None
        value = text.strip()
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            ns = iso_to_ns(value + "T00:00:00Z")
            if ns is None:
                raise ValueError(f"Not a valid date: {text!r}. Use YYYY-MM-DD or an ISO date-time.")
            return ns + 86_400_000_000_000 if end_of_day else ns
        ns = iso_to_ns(value)
        if ns is None:
            raise ValueError(f"Not a valid date: {text!r}. Use YYYY-MM-DD or an ISO date-time.")
        return ns

    start, end = one(since, False), one(until, True)
    if start is not None and end is not None and end <= start:
        raise ValueError("--until is not after --since.")
    return start, end


def project_matches(project: str, include=(), exclude=()) -> bool:
    """A case-insensitive substring match on the project folder name."""
    low = project.lower()
    if include and not any(p.lower() in low for p in include):
        return False
    return not any(p.lower() in low for p in exclude)
