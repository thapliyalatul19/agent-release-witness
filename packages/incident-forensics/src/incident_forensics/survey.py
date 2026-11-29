# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Survey rejected tool calls, retries, hook cost and guard compliance over many Claude Code session transcripts.

One streaming pass over a folder of session files (see ``agent_release_witness.traces.session_scan``).
Each errored tool result is classified by the structure of the records first and by text patterns
second (``agent_release_witness.traces.error_classes``). Nothing from a result's text is kept except
its class, a fixed subtype and, when a record or the text names one, the hook that blocked the call.
Hook runs, their durations and crashes, and what the agent did after a block are summarised by
``hooks_report`` (names, counts and durations only).
"""

from __future__ import annotations

import statistics
from collections import Counter, defaultdict
from typing import Iterable, List, Optional

from agent_release_witness.traces.error_classes import CLASS_LABELS, CLASSES, HOOK_BLOCK, UNKNOWN
from agent_release_witness.traces.sections import Document, Section, Table
from agent_release_witness.traces.session_scan import (SIMILARITY_THRESHOLD, iter_session_paths,
                                                       project_and_parent, project_matches, scan_session_file,
                                                       window_bounds)

from .hooks_report import (DEFAULT_MEDIAN_S, DEFAULT_REPEAT_MIN, HookTally, check_config, guard_sections, hook_sections)

SCHEMA_VERSION = "1.0"


def _pct(part: int, whole: int, digits: int = 1) -> str:
    return "-" if not whole else f"{100.0 * part / whole:.{digits}f}%"


def _pl(n, word):
    return f"{n} {word}" + ("" if n == 1 else "s")


def _median(values: List[float]) -> Optional[float]:
    return statistics.median(values) if values else None


def _secs(value: Optional[float]) -> str:
    if value is None:
        return "-"
    return f"{value:.1f} s" if value >= 1 else f"{value:.2f} s"


class _RetryTally:
    def __init__(self):
        self.errors = 0
        self.with_next = 0
        self.same_tool = 0
        self.identical = 0
        self.close = 0
        self.different = 0
        self.siblings = 0
        self.gaps: List[float] = []
        self.close_gaps: List[float] = []

    def add(self, retry) -> None:
        self.errors += 1
        if retry is None or retry.relation == "no_next_call":
            return
        self.with_next += 1
        self.same_tool += retry.same_tool
        self.siblings += retry.same_message
        if retry.relation == "identical":
            self.identical += 1
        elif retry.relation == "close_variant":
            self.close += 1
        else:
            self.different += 1
        if retry.gap_s is not None:
            self.gaps.append(retry.gap_s)
            if retry.relation == "close_variant":
                self.close_gaps.append(retry.gap_s)

    def as_dict(self) -> dict:
        return {"errored_calls": self.errors, "with_a_next_call": self.with_next, "same_tool": self.same_tool,
                "identical": self.identical, "close_variant": self.close, "different": self.different,
                "next_call_in_same_message": self.siblings,
                "median_gap_s": _median(self.gaps), "median_gap_close_variant_s": _median(self.close_gaps)}


def build_survey(inputs, since: Optional[str] = None, until: Optional[str] = None, projects=(),
                 exclude_projects=(), include_subagents: bool = True, min_calls: int = 30,
                 with_excerpts: bool = False, top: int = 12, progress=None, hook_patterns=(), hooks_config=None,
                 hook_median_s: float = DEFAULT_MEDIAN_S, hook_repeat_min: int = DEFAULT_REPEAT_MIN, on_count=None) -> dict:
    """Survey every session file under ``inputs``. Returns a JSON-safe dict (see ``to_document``).

    ``on_count(total)`` is called once, before reading, with the number of files found. ``progress(done)`` is called
    before each file with the number of files already looked at (read or skipped).

    ``hooks_config`` is a list of configured hook entries (``hooks_report.read_hooks_config``), or None."""
    since_ns, until_ns = window_bounds(since, until)
    seen_ids: set = set()
    sessions, sub_sessions = set(), set()
    files = {"read": 0, "main": 0, "subagent": 0, "skipped_by_project": 0, "not_a_session": 0, "no_calls": 0,
             "tool_list_missing": 0, "unreadable_lines": 0, "duplicate_calls_skipped": 0}
    calls = {"main": 0, "subagent": 0}
    errors = {"main": Counter(), "subagent": Counter()}
    subtypes: Counter = Counter()
    basis: Counter = Counter()
    per_tool = defaultdict(lambda: [0, 0])
    tool_class = defaultdict(Counter)
    hooks: Counter = Counter()
    unnamed_hooks = 0
    retry_after = defaultdict(_RetryTally)
    retry_next = defaultdict(_RetryTally)
    stop = {"main": [], "subagent": []}
    stop_summaries = 0
    stop_error_events = 0
    stop_hooks: Counter = Counter()
    never_offered: Counter = Counter()
    never_offered_calls = 0
    calls_in_files_with_list = 0
    excerpt_samples = defaultdict(Counter)
    hook_tally = HookTally()
    paths = list(iter_session_paths(inputs, include_subagents=include_subagents, since_ns=since_ns))
    if on_count is not None:
        on_count(len(paths))
    for done, path in enumerate(paths):
        if progress is not None:
            progress(done)
        project, _, is_sub, _ = project_and_parent(path)
        if not project_matches(project, projects, exclude_projects):
            files["skipped_by_project"] += 1
            continue
        scan = scan_session_file(path, since_ns, until_ns, seen_ids, with_excerpts=with_excerpts, hook_patterns=hook_patterns,
                                 collect_hooks=True, collect_guard=True)
        if not scan.is_session:
            files["not_a_session"] += 1
            continue
        if scan.first_ns is None and not scan.calls:
            files["not_a_session"] += 1
            continue
        if scan.outside_window:
            continue
        side = "subagent" if is_sub else "main"
        files["read"] += 1
        files[side] += 1
        files["unreadable_lines"] += scan.unreadable_lines
        files["duplicate_calls_skipped"] += scan.duplicate_calls_skipped
        (sub_sessions if is_sub else sessions).add(scan.unit_session)
        if not scan.calls:
            files["no_calls"] += 1
        if not scan.offered_known:
            files["tool_list_missing"] += 1
        hook_tally.add_file(scan)
        stop_summaries += scan.stop_hook_summaries
        stop_error_events += scan.stop_hook_error_events
        for block in scan.stop_hooks:
            stop[side].append(block)
            stop_hooks[block.hook or "(unnamed)"] += 1
        for call in scan.calls:
            calls[side] += 1
            name = call.name or "(unnamed tool)"
            per_tool[name][0] += 1
            if call.offer_checkable:
                calls_in_files_with_list += 1
                if call.never_offered:
                    never_offered[name] += 1
                    never_offered_calls += 1
            if call.is_error is not True:
                continue
            cl = call.classification
            errors[side][cl.error_class] += 1
            subtypes[(cl.error_class, cl.subtype)] += 1
            basis[cl.basis] += 1
            per_tool[name][1] += 1
            tool_class[name][cl.error_class] += 1
            if cl.error_class == HOOK_BLOCK:
                if cl.hook:
                    hooks[cl.hook] += 1
                else:
                    unnamed_hooks += 1
            retry_after[cl.error_class].add(call.after_result)
            retry_next[cl.error_class].add(call.next_any)
            if call.excerpt:
                excerpt_samples[(cl.error_class, cl.subtype)][call.excerpt] += 1
    total_calls = calls["main"] + calls["subagent"]
    total_errors = {c: errors["main"][c] + errors["subagent"][c] for c in CLASSES}
    error_sum = sum(total_errors.values())
    all_after, all_next = _RetryTally(), _RetryTally()
    for tally, merged in ((retry_after, all_after), (retry_next, all_next)):
        for t in tally.values():
            for attr in ("errors", "with_next", "same_tool", "identical", "close", "different", "siblings"):
                setattr(merged, attr, getattr(merged, attr) + getattr(t, attr))
            merged.gaps += t.gaps
            merged.close_gaps += t.close_gaps
    followups = [b.followup_input_tokens for side in stop.values() for b in side if b.followup_input_tokens is not None]
    result = {
        "schema_version": SCHEMA_VERSION,
        "window": {"since": since, "until": until, "basis": "UTC; a call counts when its own time is in the window"},
        "project_filter": {"include": list(projects), "exclude": list(exclude_projects)},
        "subagents_included": bool(include_subagents),
        "files": files,
        "sessions": {"main_sessions": len(sessions), "sessions_with_subagent_files": len(sub_sessions & sessions),
                     "subagent_files_attributed_by": "the session folder name in the path (<session>/subagents/)"},
        "calls": {"total": total_calls, "main": calls["main"], "subagent": calls["subagent"]},
        "errors": {"total": error_sum, "rate": (error_sum / total_calls) if total_calls else None,
                   "by_class": {c: total_errors[c] for c in CLASSES},
                   "main_by_class": dict(errors["main"]), "subagent_by_class": dict(errors["subagent"]),
                   "by_subtype": [{"class": k[0], "subtype": k[1], "count": v} for k, v in sorted(subtypes.items(), key=lambda x: -x[1])],
                   "by_basis": dict(basis), "unknown_share": (total_errors[UNKNOWN] / error_sum) if error_sum else None},
        "retries_after_result": {c: retry_after[c].as_dict() for c in CLASSES if retry_after[c].errors},
        "retries_after_result_all": all_after.as_dict(),
        "retries_next_call_in_file_order": {c: retry_next[c].as_dict() for c in CLASSES if retry_next[c].errors},
        "retries_next_call_in_file_order_all": all_next.as_dict(),
        "similarity_threshold": SIMILARITY_THRESHOLD,
        "tools_by_error_count": [{"tool": t, "calls": v[0], "errors": v[1], "rate": v[1] / v[0],
                                  "classes": dict(tool_class[t])}
                                 for t, v in sorted(per_tool.items(), key=lambda x: (-x[1][1], x[0]))[:top] if v[1]],
        "tools_by_error_rate": [{"tool": t, "calls": v[0], "errors": v[1], "rate": v[1] / v[0],
                                 "classes": dict(tool_class[t])}
                                for t, v in sorted(((t, v) for t, v in per_tool.items() if v[0] >= min_calls and v[1]),
                                                   key=lambda x: (-x[1][1] / x[1][0], x[0]))[:top]],
        "min_calls_floor": min_calls,
        "top": top,
        "blocking_hooks": {"named": [{"hook": h, "count": n} for h, n in hooks.most_common(top)],
                           "named_total": sum(hooks.values()), "unnamed": unnamed_hooks},
        "stop_hook_blocks": {
            "stop_hook_events_seen": stop_summaries,
            "stop_events_with_any_hook_error": stop_error_events,
            "by_hook": [{"hook": h, "count": n} for h, n in stop_hooks.most_common(top)],
            "blocks": len(stop["main"]) + len(stop["subagent"]), "main": len(stop["main"]),
            "subagent": len(stop["subagent"]),
            "follow_up_calls_measured": len(followups),
            "follow_up_input_side_tokens_total": sum(followups) if followups else None,
            "follow_up_input_side_tokens_median": _median(followups),
            "basis": "a Stop-hook block is a hook_blocking_error attachment with event Stop (a hook refused to let the turn end); "
                     "the follow-up call is the next model message in the same file; its size is input + cache read + cache write tokens"},
        "never_offered_calls": {"calls": never_offered_calls, "calls_checked": calls_in_files_with_list,
                                "distinct_tools": len(never_offered),
                                "top": [{"tool": t, "calls": n} for t, n in never_offered.most_common(top)],
                                "note": "A call is checkable when its file carries the request tool list, or (for mcp__ tools) a deferred-tools list. Other calls are not counted either way"},
    }
    hooks = hook_tally.result(median_s=hook_median_s, repeat_min=hook_repeat_min, top=top)
    result["guard_compliance"] = hooks.pop("guard_compliance")
    if hooks_config is not None:
        hooks["config"] = check_config(hooks_config, hook_tally, per_tool.keys())
    result["hooks"] = hooks
    if with_excerpts:
        result["excerpts_redacted"] = [
            {"class": k[0], "subtype": k[1], "excerpt": e, "count": n}
            for k, counter in sorted(excerpt_samples.items()) for e, n in counter.most_common(3)]
    return result


def to_document(s: dict) -> Document:
    files, calls, errs = s["files"], s["calls"], s["errors"]
    win = s["window"]
    scope = f"window {win['since'] or 'start'} to {win['until'] or 'end'} (UTC)"
    summary = [
        f"{_pl(files['read'], 'file')} read ({_pl(files['main'], 'session file')}, {_pl(files['subagent'], 'sub-agent file')}"
        + ("" if s["subagents_included"] else "; sub-agent files NOT included") + f"); {scope}.",
        f"{calls['total']} tool calls ({calls['main']} in main sessions, {calls['subagent']} in sub-agents); "
        f"{errs['total']} errored ({_pct(errs['total'], calls['total'], 2)}).",
    ]
    sections = []
    rows = []
    for c in CLASSES:
        n = errs["by_class"][c]
        rows.append([CLASS_LABELS[c], n, _pct(n, calls["total"], 2), _pct(n, errs["total"]),
                     errs["main_by_class"].get(c, 0), errs["subagent_by_class"].get(c, 0)])
    sec = Section("Errored calls by class", [
        f"Unknown share: {_pct(errs['by_class'][UNKNOWN], errs['total'])} of errors "
        "(no rule matched; reported as is, never folded into another class).",
        "Classes come from record structure first (permission decision, hook records), then text patterns. "
        "Result text is never printed.",
    ], [Table(["class", "errors", "of all calls", "of errors", "main", "sub-agent"], rows, numeric=[1, 2, 3, 4, 5])])
    sections.append(sec)
    sub_rows = [[CLASS_LABELS[x["class"]], x["subtype"], x["count"]] for x in errs["by_subtype"]]
    sections.append(Section("What each class is made of", [], [Table(["class", "subtype", "errors"], sub_rows, numeric=[2])]))

    def retry_rows(block):
        out = []
        for c in CLASSES:
            r = block.get(c)
            if not r:
                continue
            out.append([CLASS_LABELS[c], r["errored_calls"], r["with_a_next_call"], _pct(r["same_tool"], r["with_a_next_call"]),
                        _pct(r["identical"], r["with_a_next_call"]), _pct(r["close_variant"], r["with_a_next_call"]),
                        _pct(r["different"], r["with_a_next_call"]), _secs(r["median_gap_s"])])
        r = block["__all__"]
        out.append(["all classes", r["errored_calls"], r["with_a_next_call"], _pct(r["same_tool"], r["with_a_next_call"]),
                    _pct(r["identical"], r["with_a_next_call"]), _pct(r["close_variant"], r["with_a_next_call"]),
                    _pct(r["different"], r["with_a_next_call"]), _secs(r["median_gap_s"])])
        return out
    heads = ["after a ...", "errors", "followed by a call", "same tool", "identical", "close variant", "different", "median gap"]
    a = dict(s["retries_after_result"]); a["__all__"] = s["retries_after_result_all"]
    n = dict(s["retries_next_call_in_file_order"]); n["__all__"] = s["retries_next_call_in_file_order_all"]
    sections.append(Section("Retries after a rejection (the next call issued after the result came back)", [
        "Close variant = the same tool with arguments at least "
        f"{int(s['similarity_threshold'] * 100)}% similar (difflib ratio over the sorted JSON of the arguments, first 2,000 characters), "
        "not identical. Gap = result time to the next call's time. Arguments are compared in memory and never printed.",
    ], [Table(heads, retry_rows(a), numeric=[1, 2, 3, 4, 5, 6, 7])]))
    sibs = s["retries_next_call_in_file_order_all"]
    sections.append(Section("Same measure taken as the next call in file order (sibling calls included)", [
        f"{sibs['next_call_in_same_message']} of {sibs['with_a_next_call']} next calls were issued in the same model message as the errored "
        "call, before the model could have seen the result. Those are parallel siblings, not reactions. "
        "The gap here runs from the errored call's own time.",
    ], [Table(heads, retry_rows(n), numeric=[1, 2, 3, 4, 5, 6, 7])]))
    sections.append(Section("Top tools by error count", [], [Table(
        ["tool", "calls", "errors", "rate", "classes"],
        [[t["tool"], t["calls"], t["errors"], _pct(t["errors"], t["calls"]),
          ", ".join(f"{CLASS_LABELS[k]} {v}" for k, v in sorted(t["classes"].items(), key=lambda x: -x[1]))] for t in s["tools_by_error_count"]],
        numeric=[1, 2, 3])]))
    sections.append(Section(f"Top tools by error rate (at least {s['min_calls_floor']} calls)", [], [Table(
        ["tool", "calls", "errors", "rate", "classes"],
        [[t["tool"], t["calls"], t["errors"], _pct(t["errors"], t["calls"]),
          ", ".join(f"{CLASS_LABELS[k]} {v}" for k, v in sorted(t["classes"].items(), key=lambda x: -x[1]))] for t in s["tools_by_error_rate"]],
        numeric=[1, 2, 3])]))
    h = s["blocking_hooks"]
    sections.append(Section("Hooks that blocked tool calls", [
        f"{h['named_total']} blocks name their hook; {h['unnamed']} do not (no record or text names it)."],
        [Table(["hook", "blocked calls"], [[x["hook"], x["count"]] for x in h["named"]], numeric=[1])]))
    st = s["stop_hook_blocks"]
    sections.append(Section("Stop-hook blocks", [
        f"{_pl(st['blocks'], 'Stop-hook block')} ({st['main']} in main sessions, {st['subagent']} in sub-agents) across "
        f"{_pl(st['stop_hook_events_seen'], 'Stop-hook event')}; {st['stop_events_with_any_hook_error']} of those events reported some hook error, "
        "blocking or not.",
        (f"{_pl(st['follow_up_calls_measured'], 'follow-up model call')} read {st['follow_up_input_side_tokens_total']:,} input-side tokens "
         f"in all (median {st['follow_up_input_side_tokens_median']:,.0f}); input-side = plain input + cache read + cache write.")
        if st["follow_up_calls_measured"] else "No follow-up model call could be measured.",
        st["basis"] + "."],
        [Table(["Stop hook", "blocks"], [[x["hook"], x["count"]] for x in st["by_hook"]], numeric=[1])] if st["by_hook"] else []))
    sections += guard_sections(s["guard_compliance"], s["top"])
    sections += hook_sections(s["hooks"], s["top"], s["hooks"].get("config"))
    n_o = s["never_offered_calls"]
    sections.append(Section("Calls to a tool name that was never offered", [
        f"{n_o['calls']} of {n_o['calls_checked']} checkable calls ({_pl(n_o['distinct_tools'], 'distinct name')}) named a tool that the "
        f"session's own tool list does not contain. {n_o['note']}."],
        [Table(["tool", "calls"], [[x["tool"], x["calls"]] for x in n_o["top"]], numeric=[1])] if n_o["top"] else []))
    if "excerpts_redacted" in s:
        sections.append(Section("Redacted excerpts (requested with --include-excerpts)", [
            "Paths, long ids and numbers are replaced and each excerpt is cut to 100 characters. Up to 3 per class and subtype."],
            [Table(["class", "subtype", "count", "excerpt"], [[CLASS_LABELS[x["class"]], x["subtype"], x["count"], x["excerpt"]]
                                                           for x in s["excerpts_redacted"]], numeric=[2])]))
    footer = [f"{files['tool_list_missing']} of {files['read']} files carry no tool list (a missing measurement for the never-offered check).",
              f"{files['no_calls']} files had no tool call in the window; {files['duplicate_calls_skipped']} repeated tool ids from "
              f"resumed sessions were counted once; {files['unreadable_lines']} unreadable lines skipped.",
              "Sub-agent files are attributed to their session by folder name. Privacy: tool names, hook names and counts only"
              + ("; redacted excerpts are included because you asked for them." if "excerpts_redacted" in s else ".")]
    return Document("Rejected calls, retries and hooks across agent sessions", summary, sections, footer)
