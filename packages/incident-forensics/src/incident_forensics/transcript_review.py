# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Grouped, transcript-worded findings for one Claude Code session.

``analyze`` on a transcript used to report one identical sentence per failed span, worded for
telemetry. This module reads the same session (and its sub-agent files) with the streaming scanner
and returns findings grouped by error class and tool, with counts, first and last line references,
retry chains and Stop-hook blocks. Result text is classified and dropped: only classes, tool names
and hook names remain. Hook runs recorded in the session (cost, cancelled runs, crashes) and what the agent
did after a hook block are summarised in one compact finding each (see ``hooks_report``).
"""

from collections import Counter, defaultdict
from statistics import median

from agent_release_witness.traces import session_scan
from agent_release_witness.traces.error_classes import CLASS_LABELS, CLASSES

from agent_release_witness.traces.guard_follow import FollowTally

from .hooks_report import compact_detail, compact_for_scans, guard_phrase
from .transcripts import transcript_format

SESSION = "claude-code-session"
MAX_SPAN_REFS = 25


def _plural(n, word):
    return f"{n} {word}" + ("" if n == 1 else "s")


def build_review(path, spans, show_labels=True, include_subagents=True, hook_patterns=()):
    """The review dict for a Claude Code session file, or ``None`` for any other input."""
    if transcript_format(path, "auto") != SESSION:
        return None
    scans = session_scan.scan_session_with_subagents(path, include_subagents=include_subagents, hook_patterns=hook_patterns,
                                                     collect_hooks=True, collect_guard=True)
    sub_files = sum(1 for s in scans if s.is_subagent_file)
    span_for = {s.source: s.span_id for s in spans if s.attrs.get("gen_ai.operation.name") == "execute_tool"}
    aliases = {}

    def tool_name(name):
        name = name or "(unnamed tool)"
        return name if show_labels else aliases.setdefault(name, f"tool-{len(aliases) + 1}")

    def ref(item):
        scan, call = item
        return f"{scan.label}:{call.line}"

    def span_ids(items):
        ids = []
        for scan, call in items:
            key = f"{scan.label}:{call.line},{call.result_line}" if call.result_line else f"{scan.label}:{call.line}"
            if key in span_for:
                ids.append(span_for[key])
        return list(dict.fromkeys(ids))[:MAX_SPAN_REFS]

    groups = defaultdict(list)
    never_offered = defaultdict(list)
    by_class = Counter()
    total = errored = 0
    for scan in scans:
        for call in scan.calls:
            total += 1
            if call.never_offered:
                never_offered[call.name].append((scan, call))
            if call.is_error is True:
                errored += 1
                by_class[call.classification.error_class] += 1
                groups[(call.classification.error_class, call.name)].append((scan, call))

    findings, rows = [], []
    for (klass, name), items in sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0][0], kv[0][1] or "")):
        n = len(items)
        subtypes = Counter(c.classification.subtype for _, c in items)
        hooks = Counter(c.classification.hook for _, c in items if c.classification.hook)
        tool = tool_name(name)
        retries = [c.after_result for _, c in items if c.after_result is not None and c.after_result.relation != "no_next_call"]
        again = [r for r in retries if r.same_tool]
        near = [r for r in again if r.relation in ("identical", "close_variant")]
        gaps = [r.gap_s for r in retries if r.gap_s is not None]
        text = f"{_plural(n, 'call')} to `{tool}` errored and {'was' if n == 1 else 'were'} classified as {CLASS_LABELS[klass]}"
        if len(subtypes) > 1 or next(iter(subtypes)) not in ("tool_error", "unmatched"):
            text += " (" + ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in subtypes.most_common()) + ")"
        text += "."
        if hooks:
            text += " Hook: " + ", ".join(f"{h} ({v})" for h, v in hooks.most_common(4)) + "."
        text += f" First at {ref(items[0])}, last at {ref(items[-1])}."
        follows = FollowTally()
        for _, c in items:
            if c.guard is not None:
                follows.add(c.guard)
        if follows.total:
            text += " " + guard_phrase(follows)
        if retries:
            text += (f" The agent's next call was the same tool again {len(again)} of {len(retries)} times "
                     f"({len(near)} with identical or near-identical arguments)")
            text += f"; median {median(gaps):.1f} s after the result." if gaps else "."
        findings.append({"code": "tool_errors", "title": f"{tool}: {CLASS_LABELS[klass]} x{n}", "detail": text,
                         "span_ids": span_ids(items), "count": n, "error_class": klass, "tool": tool,
                         "first_ref": ref(items[0]), "last_ref": ref(items[-1])})
        rows.append({"error_class": klass, "tool": tool, "count": n, "subtypes": dict(subtypes), "hooks": dict(hooks),
                     "first_ref": ref(items[0]), "last_ref": ref(items[-1])})

    chains = []
    for scan in scans:
        by_id = {c.tool_id: c for c in scan.calls}
        for chain in session_scan.retry_chains(scan):
            chain["file"] = scan.label
            chain["_items"] = [(scan, by_id[t]) for t in chain["tool_ids"] if t in by_id]
            chains.append(chain)
    by_tool = defaultdict(list)
    for chain in chains:
        by_tool[chain["tool"]].append(chain)
    for name, items in sorted(by_tool.items(), key=lambda kv: (-sum(c["attempts"] for c in kv[1]), kv[0] or "")):
        longest = max(items, key=lambda c: c["attempts"])
        ok = sum(c["outcome"] == "ok" for c in items)
        bad = sum(c["outcome"] == "error" for c in items)
        tool = tool_name(name)
        text = (f"{_plural(len(items), 'retry chain')} on `{tool}`: the agent called it again with the same or near-identical "
                f"arguments right after an error. Longest chain {longest['attempts']} attempts "
                f"({longest['file']}:{longest['first_line']} to line {longest['last_line']}). "
                f"{ok} ended in success, {bad} in another error.")
        findings.append({"code": "retry_chain", "title": f"{tool}: {_plural(len(items), 'retry chain')}", "detail": text,
                         "span_ids": span_ids([i for ch in items for i in ch["_items"]]), "count": len(items), "tool": tool,
                         "first_ref": f"{items[0]['file']}:{items[0]['first_line']}",
                         "last_ref": f"{items[-1]['file']}:{items[-1]['last_line']}"})

    stops = [(s, b) for s in scans for b in s.stop_hooks]
    stop_summary = None
    if stops:
        hook_count = Counter(b.hook or "(unnamed hook)" for _, b in stops)
        follow = [b.followup_input_tokens for _, b in stops if b.followup_input_tokens is not None]
        text = (f"{_plural(len(stops), 'Stop-hook block')} kept the agent working after it tried to finish "
                f"({', '.join(f'{h} {v}' for h, v in hook_count.most_common(4))}).")
        if follow:
            text += f" The {len(follow)} follow-up model calls read {sum(follow):,} input-side tokens in all."
        findings.append({"code": "stop_hook_block", "title": f"Stop hook kept the agent going x{len(stops)}", "detail": text,
                         "span_ids": [], "count": len(stops), "first_ref": f"{stops[0][0].label}:{stops[0][1].line}",
                         "last_ref": f"{stops[-1][0].label}:{stops[-1][1].line}"})
        stop_summary = {"blocks": len(stops), "follow_up_calls_measured": len(follow),
                        "follow_up_input_side_tokens": sum(follow) if follow else None}
    hook_summary = compact_for_scans(scans)
    if hook_summary is not None:
        findings.append({"code": "hook_health", "title": f"Hooks: {hook_summary['runs']} runs, {hook_summary['seconds']:.0f} s",
                         "detail": compact_detail(hook_summary), "span_ids": [], "count": hook_summary["runs"]})
    for name, items in sorted(never_offered.items(), key=lambda kv: (-len(kv[1]), kv[0] or "")):
        tool = tool_name(name)
        findings.append({"code": "unoffered_tool_call", "title": f"{tool}: called but never offered x{len(items)}",
                         "detail": f"`{tool}` was called {_plural(len(items), 'time')}, first at {ref(items[0])}, but the "
                                   "session's own tool list does not contain it.",
                         "span_ids": span_ids(items), "count": len(items), "tool": tool,
                         "first_ref": ref(items[0]), "last_ref": ref(items[-1])})
    review = {"findings": findings, "groups": rows,
            "summary": {"tool_calls": total, "errored_calls": errored,
                        "by_class": {c: by_class[c] for c in CLASSES if by_class[c]},
                        "session_files": 1, "subagent_files": sub_files, "subagents_included": bool(include_subagents),
                        "retry_chains": len(chains), "stop_hooks": stop_summary, "hooks": hook_summary,
                        "tool_lists_missing": sum(1 for s in scans if not s.offered_known)}}
    review["summary_line"] = summary_line(review)
    return review


def summary_line(review):
    """The one-line outcome for a transcript, naming whether sub-agent files were read."""
    s = review["summary"]
    files = ("the session file only (no sub-agent files)" if not s["subagent_files"] else
             f"the session file plus {_plural(s['subagent_files'], 'sub-agent file')}")
    if not s["subagents_included"]:
        files = "the session file only (sub-agent files were not read)"
    if not s["errored_calls"]:
        return f"No tool call errored in {_plural(s['tool_calls'], 'tool call')} ({files})"
    parts = ", ".join(f"{n} {CLASS_LABELS[c]}" for c, n in s["by_class"].items())
    return f"{s['errored_calls']} of {_plural(s['tool_calls'], 'tool call')} errored: {parts} ({files})"
