# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Hook cost, hook health and guard compliance over Claude Code session transcripts.

Fed one scanned file at a time (``HookTally.add_file``, scans made with ``collect_hooks`` and
``collect_guard``), it keeps counts and duration lists per hook and nothing else: no command line,
no stderr text, no prompt or result text. A hook is named by the script or program in its command.
Some records name a hook only by position (``command hook 3``) or not at all; those runs are
grouped by event and tool matcher as ``(unnamed: <event> on <tool>)``, their share is reported, and
no name is ever guessed from a position.

Reading rules (stated in the report too):

* Durations are the hook's own ``durationMs``, RAW: this package does not remove laptop-sleep or
  idle time. Hook durations are measured by the agent harness, so sleep rarely inflates them, but a
  cancelled hook is shown beside its timeout. Tool seconds are call-to-result times and DO include the
  call's pre-tool hooks and any permission wait; calls longer than a cap are listed apart.
* Stop and SubagentStop runs come from the ``stop_hook_summary`` records (every hook that ran), not
  from the Stop attachments (only the ones that produced output).
* A crash is a ``hook_non_blocking_error`` record. A policy block is a hook that refused a tool call (or
  a Stop). Blocks are policy working as designed, not crashes, and are counted separately.
* A "per-call event" is PreToolUse, PostToolUse or PostToolUseFailure.
"""

from __future__ import annotations

import math
import re
import statistics
from collections import Counter, defaultdict
from typing import Dict, Iterable, List, Optional, Set, Tuple

from agent_release_witness.traces.error_classes import HOOK_BLOCK
from agent_release_witness.traces.guard_follow import LABELS as GUARD_LABELS, LABEL_TEXT as GUARD_TEXT, FollowTally
from agent_release_witness.traces.hook_records import (CRASH_CLASSES, CRASH_LABELS, PER_CALL_EVENTS, SUMMARY_EVENTS,
                                                       UNNAMED, block_key)
from agent_release_witness.traces.sections import Section, Table

DEFAULT_MEDIAN_S = 1.0
DEFAULT_REPEAT_MIN = 3
TOOL_SECONDS_CAP_S = 3600.0
SHELL_TOOLS = ("Bash", "PowerShell")
UNNAMED_BLOCK = "(unnamed)"


def pctl(values: List[float], p: float) -> Optional[float]:
    """Nearest-rank percentile."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, min(len(ordered) - 1, math.ceil(p / 100.0 * len(ordered)) - 1))]


def _med(values):
    return statistics.median(values) if values else None


class _Stat:
    __slots__ = ("event", "label", "named", "runs", "durs", "no_duration", "cancelled", "cancelled_ms", "timed_out",
                 "crash", "exits", "sigs", "stop_blocks", "policy_blocks")

    def __init__(self, event: str, label: str, named: bool):
        self.event, self.label, self.named = event, label, named
        self.runs = 0
        self.durs: List[float] = []
        self.no_duration = 0
        self.cancelled = 0
        self.cancelled_ms = 0.0
        self.timed_out = 0
        self.crash: Counter = Counter()
        self.exits: Counter = Counter()
        self.sigs: Counter = Counter()
        self.stop_blocks = 0
        self.policy_blocks = 0


class HookTally:
    def __init__(self):
        self.stats: Dict[Tuple[str, str], _Stat] = {}
        self.by_tool_record: Dict[Tuple[str, str], List[float]] = defaultdict(list)  # (event, tool) -> durations (ms)
        self.files = 0
        self.runs = 0
        self.unnamed_runs = 0
        self.unnamed_ms = 0.0
        self.all_ms = 0.0
        self.tool_seconds = 0.0
        self.tool_calls_timed = 0
        self.tool_calls_over_cap = 0
        self.tool_seconds_over_cap = 0.0
        self.join_runs = 0
        self.join_matched = 0
        self.join_multi = 0
        self.join_overlap = 0
        self.per_call: Dict[str, Tuple[List[float], List[float]]] = {}
        self.block_names: Counter = Counter()  # key -> policy blocks of tool calls
        self.block_labels: Dict[str, str] = {}
        self.guard_all = FollowTally()
        self.guard_by_hook: Dict[str, FollowTally] = defaultdict(FollowTally)
        self.guard_by_tool: Dict[str, FollowTally] = defaultdict(FollowTally)
        self.known_tools: Set[str] = set()
        self.runs_by_event_key: Counter = Counter()
        self.unnamed_by_event: Counter = Counter()

    # ---- feeding

    def _stat(self, event: str, label: str, named: bool, key: str) -> _Stat:
        k = (event, key if named else label)
        s = self.stats.get(k)
        if s is None:
            s = self.stats[k] = _Stat(event, label, named)
        elif named and len(label) < len(s.label):
            s.label = label
        return s

    def add_file(self, scan) -> None:
        self.files += 1
        self.known_tools.update(scan.offered)
        calls_by_id = {c.tool_id: c for c in scan.calls}
        pre_by_id: Dict[str, List[float]] = defaultdict(list)
        for run in scan.hook_runs:
            named = bool(run.script)
            s = self._stat(run.event, run.label, named, block_key(run.script))
            if run.outcome == "blocked" and run.event in SUMMARY_EVENTS:
                s.stop_blocks += 1
            if run.counts_as_run:
                s.runs += 1
                self.runs += 1
                self.runs_by_event_key[(run.event, block_key(run.script))] += 1
                if not named:
                    self.unnamed_runs += 1
                    self.unnamed_by_event[run.event] += 1
                if run.duration_ms is not None:
                    s.durs.append(run.duration_ms)
                    self.all_ms += run.duration_ms
                    if not named:
                        self.unnamed_ms += run.duration_ms
                    if run.tool:
                        self.by_tool_record[(run.event, run.tool)].append(run.duration_ms)
                else:
                    s.no_duration += 1
                if run.event == "PreToolUse" and run.tool_use_id:
                    self.join_runs += 1
                    if run.duration_ms is not None:
                        pre_by_id[run.tool_use_id].append(run.duration_ms)
            if run.outcome == "cancelled":
                s.cancelled += 1
                s.cancelled_ms += run.duration_ms or 0.0
                s.timed_out += 1 if run.timed_out else 0
            elif run.outcome == "error":
                s.crash[run.crash_class or "other"] += 1
                s.exits[run.exit_code] += 1
                s.sigs[(run.exit_code, run.crash_class, run.error_sig)] += 1
        for tid, durs in pre_by_id.items():
            call = calls_by_id.get(tid)
            if call is None:
                continue
            self.join_matched += len(durs)
            wall = (call.result_ns - call.ts_ns) / 1e9 if call.result_ns is not None and call.ts_ns is not None else None
            if len(durs) >= 2 and wall is not None and wall >= 0:
                self.join_multi += 1
                if sum(durs) / 1000.0 > wall:
                    self.join_overlap += 1
            if call.name:
                sums, maxes = self.per_call.setdefault(call.name or "(unnamed tool)", ([], []))
                sums.append(sum(durs) / 1000.0)
                maxes.append(max(durs) / 1000.0)
        for call in scan.calls:
            if call.ts_ns is not None and call.result_ns is not None and call.result_ns >= call.ts_ns:
                seconds = (call.result_ns - call.ts_ns) / 1e9
                self.tool_calls_timed += 1
                if seconds > TOOL_SECONDS_CAP_S:
                    self.tool_calls_over_cap += 1
                    self.tool_seconds_over_cap += seconds
                else:
                    self.tool_seconds += seconds
            cl = call.classification
            if call.is_error is True and cl is not None and cl.error_class == HOOK_BLOCK:
                name = cl.hook or UNNAMED_BLOCK
                key = block_key(name) or UNNAMED_BLOCK
                self.block_names[key] += 1
                self.block_labels.setdefault(key, name)
                if call.guard is not None:
                    self.guard_all.add(call.guard)
                    self.guard_by_hook[key].add(call.guard)
                    self.guard_by_tool[call.name or "(unnamed tool)"].add(call.guard)

    # ---- result

    def result(self, median_s: float = DEFAULT_MEDIAN_S, repeat_min: int = DEFAULT_REPEAT_MIN, top: int = 12) -> dict:
        per_event: Dict[str, dict] = {}
        rows = []
        block_keys_used: Set[str] = set()
        for (event, key), s in self.stats.items():
            durs = s.durs
            blocks_policy = 0
            if event in PER_CALL_EVENTS and s.named and key in self.block_names and key not in block_keys_used:
                blocks_policy = self.block_names[key]
                block_keys_used.add(key)
            s.policy_blocks = blocks_policy
            repeated = [(sig, n) for sig, n in s.sigs.items() if n >= repeat_min and sig[2] is not None]
            rows.append({
                "hook": s.label, "named": s.named, "event": event, "runs": s.runs, "runs_without_duration": s.no_duration,
                "median_s": _sec(_med(durs)), "p95_s": _sec(pctl(durs, 95)), "max_s": _sec(max(durs) if durs else None),
                "total_s": round(sum(durs) / 1000.0, 1), "cancelled": s.cancelled, "cancelled_timed_out": s.timed_out,
                "cancelled_seconds": round(s.cancelled_ms / 1000.0, 1),
                "crashes": sum(s.crash.values()), "crash_classes": {c: s.crash[c] for c in CRASH_CLASSES if s.crash[c]},
                "crash_exit_codes": {str(k): v for k, v in sorted(s.exits.items(), key=lambda kv: -kv[1])[:5]},
                "repeated_crash": [{"exit_code": sig[0], "class": sig[1], "times": n} for sig, n in sorted(repeated, key=lambda kv: -kv[1])],
                "blocks": blocks_policy + s.stop_blocks, "per_call_event": event in PER_CALL_EVENTS})
            e = per_event.setdefault(event, {"event": event, "runs": 0, "durs": [], "cancelled": 0, "cancelled_s": 0.0,
                                             "crashes": 0, "blocks": 0, "unnamed": 0})
            e["runs"] += s.runs
            e["durs"] += durs
            e["cancelled"] += s.cancelled
            e["cancelled_s"] += s.cancelled_ms / 1000.0
            e["crashes"] += sum(s.crash.values())
            e["blocks"] += blocks_policy + s.stop_blocks
            e["unnamed"] += 0 if s.named else s.runs
        # policy blocks whose name matched no hook that ran: their own rows
        for key, n in self.block_names.items():
            if key in block_keys_used:
                continue
            rows.append({"hook": self.block_labels[key], "named": key != UNNAMED_BLOCK, "event": "(tool call blocked)", "runs": 0,
                         "runs_without_duration": 0, "median_s": None, "p95_s": None, "max_s": None, "total_s": 0.0, "cancelled": 0,
                         "cancelled_timed_out": 0, "cancelled_seconds": 0.0, "crashes": 0, "crash_classes": {}, "crash_exit_codes": {},
                         "repeated_crash": [], "blocks": n, "per_call_event": False, "blocks_only": True})
            ev = per_event.setdefault("(tool call blocked)", {"event": "(tool call blocked)", "runs": 0, "durs": [], "cancelled": 0,
                                                              "cancelled_s": 0.0, "crashes": 0, "blocks": 0, "unnamed": 0})
            ev["blocks"] += n
        rows.sort(key=lambda r: (-r["total_s"], -r["blocks"], r["hook"]))
        events = []
        for name, e in sorted(per_event.items(), key=lambda kv: -sum(kv[1]["durs"])):
            events.append({"event": name, "runs": e["runs"], "median_s": _sec(_med(e["durs"])), "p95_s": _sec(pctl(e["durs"], 95)),
                           "max_s": _sec(max(e["durs"]) if e["durs"] else None), "total_s": round(sum(e["durs"]) / 1000.0, 1),
                           "cancelled": e["cancelled"], "cancelled_seconds": round(e["cancelled_s"], 1), "crashes": e["crashes"],
                           "blocks": e["blocks"], "unnamed_runs": e["unnamed"], "per_call_event": name in PER_CALL_EVENTS})
        tool_rows = []
        for (event, tool), durs in sorted(self.by_tool_record.items(), key=lambda kv: -sum(kv[1])):
            tool_rows.append({"event": event, "tool": tool, "records": len(durs), "median_s": _sec(_med(durs)),
                              "p95_s": _sec(pctl(durs, 95)), "total_s": round(sum(durs) / 1000.0, 1)})
        per_call_rows = []
        for tool, (sums, maxes) in sorted(self.per_call.items(), key=lambda kv: -len(kv[1][0]))[:top]:
            per_call_rows.append({"tool": tool, "calls": len(sums), "median_sum_s": round(_med(sums), 3), "median_slowest_hook_s": round(_med(maxes), 3)})
        per_call_seconds = sum(sum(s.durs) for (ev, _k), s in self.stats.items() if ev in PER_CALL_EVENTS) / 1000.0
        cancelled_total = sum(r["cancelled"] for r in rows)
        cancelled_s = sum(r["cancelled_seconds"] for r in rows)
        findings = self._findings(rows, events, median_s, repeat_min, cancelled_total, cancelled_s)
        return {
            "basis": "hook_success / hook_cancelled / hook_non_blocking_error / hook_blocking_error records for tool, session and prompt "
                     "events; stop_hook_summary records for Stop and SubagentStop (every hook that ran). Durations are the harness's own "
                     "durationMs, raw (no quiet-time removal). A crash is a non-blocking hook error; a block is a policy refusal.",
            "files_with_hook_records": self.files,
            "runs_total": self.runs, "runs_named": self.runs - self.unnamed_runs, "runs_unnamed": self.unnamed_runs,
            "runs_unnamed_share": (self.unnamed_runs / self.runs) if self.runs else None,
            "seconds_total": round(self.all_ms / 1000.0, 1), "seconds_unnamed_share": (self.unnamed_ms / self.all_ms) if self.all_ms else None,
            "seconds_per_call_events": round(per_call_seconds, 1),
            "tool_seconds": {"total": round(self.tool_seconds, 1), "calls_timed": self.tool_calls_timed,
                             "cap_s": TOOL_SECONDS_CAP_S, "calls_over_cap": self.tool_calls_over_cap,
                             "seconds_over_cap": round(self.tool_seconds_over_cap, 1),
                             "note": "call-to-result time; it includes the call's pre-tool hooks and any permission wait. Calls longer than the cap "
                                     "(a sleeping laptop looks like a very long call) are kept out of the total and counted apart."},
            "per_call_hook_seconds_over_tool_seconds": (per_call_seconds / self.tool_seconds) if self.tool_seconds else None,
            "median_threshold_s": median_s, "repeat_min": repeat_min,
            "join": {"pretool_runs_with_tool_use_id": self.join_runs, "matched_to_a_scanned_call": self.join_matched,
                     "matched_share": (self.join_matched / self.join_runs) if self.join_runs else None,
                     "calls_with_two_or_more_pretool_hooks": self.join_multi,
                     "of_which_summed_hook_time_exceeds_call_time": self.join_overlap,
                     "reading": "when the summed time of a call's pre-tool hooks exceeds the call's own wall time, those hooks ran in parallel and a call pays the slowest one, not the sum"},
            "by_event": events, "by_event_and_tool": tool_rows[: max(top, 12)], "per_call_pretool": per_call_rows,
            "by_hook": rows, "findings": findings,
            "guard_compliance": self.guard_result(top),
        }

    def _findings(self, rows, events, median_s, repeat_min, cancelled_total, cancelled_s) -> List[dict]:
        out = []
        for r in rows:
            if r["per_call_event"] and r["median_s"] is not None and r["median_s"] > median_s and r["runs"] >= 3:
                out.append({"code": "slow_per_call_hook", "hook": r["hook"], "event": r["event"], "count": r["runs"],
                            "detail": f"{r['hook']} ({r['event']}) ran {r['runs']} times with a median of {r['median_s']:.2f} s (threshold {median_s:g} s); "
                                      f"{r['total_s']:.0f} s in all. A per-call hook is paid on every call."})
        if cancelled_total:
            by_event = ", ".join(f"{e['event']} {e['cancelled']}" for e in events if e["cancelled"])
            out.append({"code": "cancelled_hooks", "hook": None, "event": None, "count": cancelled_total,
                        "detail": f"{cancelled_total} hook runs were cancelled, losing {cancelled_s:.0f} s ({by_event})."})
        for r in rows:
            for rep in r["repeated_crash"]:
                out.append({"code": "repeated_crash", "hook": r["hook"], "event": r["event"], "count": rep["times"],
                            "detail": f"{r['hook']} ({r['event']}) crashed {rep['times']} times with the same error (exit code {rep['exit_code']}, "
                                      f"{CRASH_LABELS.get(rep['class'], rep['class'])})."})
        return out

    def guard_result(self, top: int) -> dict:
        def row(name, tally):
            d = tally.as_dict()
            d["name"] = name
            return d
        by_hook = [row(self.block_labels.get(k, k), t) for k, t in self.guard_by_hook.items()]
        by_hook.sort(key=lambda d: (-d["blocks"], d["name"]))
        by_tool = [row(k, t) for k, t in self.guard_by_tool.items()]
        by_tool.sort(key=lambda d: (-d["blocks"], d["name"]))
        return {"overall": self.guard_all.as_dict(), "by_hook": by_hook, "by_tool": by_tool[:top],
                "rules": GUARD_RULES}


GUARD_RULES = (
    "The reaction is read from up to 3 calls issued after the block's result came back, all within 180 s of it; calls issued in the same model "
    "message as the blocked call (siblings) are not reactions and are skipped. The first call that relates to the blocked call decides: "
    "same tool with an identical input = same call again; same tool and target made smaller (a path below the blocked one, fewer targets, a limit, "
    "depth or offset added, a recursion flag removed, a shorter command) = narrowed; another tool or form sharing a target or at least half the words "
    "= changed form; calls that follow but none relates, or no call within the window while the record continues = abandoned; the record ends = unknown. "
    "'Followed the guard' counts narrowed and changed form whose follow-up call was not blocked again. A rough, rule-based read of argument text "
    "in memory; it is not a judgement of intent.")


def _sec(ms: Optional[float]) -> Optional[float]:
    return None if ms is None else round(ms / 1000.0, 3)


# ----------------------------------------------------------------------------------------------
# Compact result for one session (the analyze command)


def compact_for_scans(scans, median_s: float = DEFAULT_MEDIAN_S) -> Optional[dict]:
    """A short hook summary for one session and its sub-agent files, or None when no hook run was recorded."""
    tally = HookTally()
    for scan in scans:
        tally.add_file(scan)
    if not tally.all_ms and not any(s.cancelled or s.crash for s in tally.stats.values()):
        return None  # nothing to say: no timed hook run, no cancellation, no crash
    res = tally.result(median_s=median_s, repeat_min=2, top=5)
    slow = [r for r in res["by_hook"] if r["per_call_event"] and r["median_s"] is not None and r["median_s"] > median_s and r["runs"] >= 3]
    return {"runs": res["runs_total"], "unnamed_share": res["runs_unnamed_share"], "seconds": res["seconds_total"],
            "cancelled": sum(r["cancelled"] for r in res["by_hook"]), "cancelled_seconds": round(sum(r["cancelled_seconds"] for r in res["by_hook"]), 1),
            "crashes": sum(r["crashes"] for r in res["by_hook"]),
            "crash_classes": dict(Counter(c for r in res["by_hook"] for c, n in r["crash_classes"].items() for _ in range(n))),
            "slow_per_call_hooks": [{"hook": r["hook"], "event": r["event"], "median_s": r["median_s"], "runs": r["runs"]} for r in slow[:5]],
            "slowest_by_total": [{"hook": r["hook"], "event": r["event"], "runs": r["runs"], "median_s": r["median_s"], "total_s": r["total_s"]}
                                 for r in res["by_hook"] if not r.get("blocks_only")][:3]}


def compact_detail(c: dict) -> str:
    parts = [f"{c['runs']} hook runs, {c['seconds']:.0f} s of hook time (durations raw)"]
    if c["unnamed_share"]:
        parts.append(f"{100 * c['unnamed_share']:.0f}% of runs are named by position only")
    if c["slow_per_call_hooks"]:
        parts.append("slow per-call: " + ", ".join(f"{h['hook']} ({h['event']}) median {h['median_s']:.2f} s x{h['runs']}" for h in c["slow_per_call_hooks"]))
    if c["cancelled"]:
        parts.append(f"{c['cancelled']} cancelled, {c['cancelled_seconds']:.0f} s lost")
    if c["crashes"]:
        parts.append(f"{c['crashes']} crashed ({', '.join(f'{CRASH_LABELS[k]} {v}' for k, v in c['crash_classes'].items())})")
    return "; ".join(parts) + "."


def guard_phrase(t: FollowTally) -> str:
    d = t.as_dict()
    bits = [f"{GUARD_TEXT[label]} {d[label]}" for label in GUARD_LABELS if d[label]]
    text = f"After {d['blocks']} {'block' if d['blocks'] == 1 else 'blocks'}: " + ", ".join(bits)
    return text + f". {d['followed_guard']} followed the guard (narrowed or changed form, not blocked again)."


# ----------------------------------------------------------------------------------------------
# Document sections


def _pct(part, whole, digits=1):
    return "-" if not whole else f"{100.0 * part / whole:.{digits}f}%"


def _s(value, digits=2):
    return "-" if value is None else (f"{value:.{digits}f}" if value < 100 else f"{value:,.0f}")


def hook_sections(h: dict, top: int, config: Optional[dict] = None) -> List[Section]:
    if not h["runs_total"] and not any(r["blocks"] for r in h["by_hook"]):
        return [Section("Hook cost and health", ["No hook run is recorded in these transcripts' window (a missing record, not proof that no hook ran)."])]
    ts = h["tool_seconds"]
    lines = [
        f"{h['runs_total']:,} hook runs recorded in {h['files_with_hook_records']} files; {h['runs_unnamed']:,} ({_pct(h['runs_unnamed'], h['runs_total'])}) "
        "name their hook by position only or not at all, and are grouped by event and tool as "
        f"{UNNAMED}: event on tool) rather than guessed. Hook time {h['seconds_total']:,.0f} s in all, of which {h['seconds_per_call_events']:,.0f} s on "
        f"per-call events (pre/post tool).",
        f"For context, tool calls took {ts['total']:,.0f} s call-to-result over {ts['calls_timed']:,} calls ({ts['calls_over_cap']} longer than "
        f"{ts['cap_s']:.0f} s, {ts['seconds_over_cap']:,.0f} s, kept out). " + ts["note"],
        "Durations are raw: no quiet-time (laptop sleep) removal is applied by this tool; the harness measures a hook's own duration, so sleep rarely inflates it.",
        f"Joined to calls: {h['join']['matched_share'] * 100:.0f}% of pre-tool hook records carry a tool-use id that matches a scanned call. "
        f"{h['join']['of_which_summed_hook_time_exceeds_call_time']} of {h['join']['calls_with_two_or_more_pretool_hooks']} calls with two or more pre-tool hooks "
        "show hook time summed above the call's own time (hooks run in parallel there)." if h["join"]["matched_share"] is not None else
        "No pre-tool hook record carries a tool-use id to join to a call.",
    ]
    for f in h["findings"][:top * 2]:
        lines.append("Finding: " + f["detail"])
    tables = [
        Table(["event", "runs", "median s", "p95 s", "max s", "total s", "cancelled", "seconds lost", "crashes", "blocks", "unnamed runs"],
              [[e["event"], e["runs"], _s(e["median_s"]), _s(e["p95_s"]), _s(e["max_s"]), _s(e["total_s"]), e["cancelled"], _s(e["cancelled_seconds"], 0),
                e["crashes"], e["blocks"], e["unnamed_runs"]] for e in h["by_event"]], numeric=list(range(1, 11))),
        Table(["hook", "event", "runs", "median s", "p95 s", "max s", "total s", "cancelled", "seconds lost", "crashes", "blocks"],
              [[r["hook"], r["event"], r["runs"], _s(r["median_s"]), _s(r["p95_s"]), _s(r["max_s"]), _s(r["total_s"]), r["cancelled"],
                _s(r["cancelled_seconds"], 0), r["crashes"], r["blocks"]] for r in h["by_hook"][: top * 2]],
              note=f"The {min(len(h['by_hook']), top * 2)} hooks with the most hook time of {len(h['by_hook'])}; the JSON lists every one. "
                   "A positional row combines every hook of that event and tool that the records do not name.", numeric=list(range(2, 11))),
        Table(["event : tool matcher", "records", "median s", "p95 s", "total s"],
              [[f"{r['event']}:{r['tool']}", r["records"], _s(r["median_s"]), _s(r["p95_s"]), _s(r["total_s"])] for r in h["by_event_and_tool"]],
              note="All hooks of one event and tool together: this is the per-record view (a call with two hooks counts twice).", numeric=[1, 2, 3, 4]),
    ]
    if h["per_call_pretool"]:
        tables.append(Table(["tool", "calls with pre-tool hooks", "median hook time, summed s", "median slowest hook s"],
                            [[r["tool"], r["calls"], _s(r["median_sum_s"]), _s(r["median_slowest_hook_s"])] for r in h["per_call_pretool"]],
                            note="Per call, not per record: summed over a call's pre-tool hooks, and the slowest of them (what a call pays when hooks run in parallel).",
                            numeric=[1, 2, 3]))
    crashers = [r for r in h["by_hook"] if r["crashes"]]
    if crashers:
        tables.append(Table(["hook", "event", "crashes", "interpreter or launch failure", "timeout", "script exception", "other", "exit codes"],
                            [[r["hook"], r["event"], r["crashes"], r["crash_classes"].get("launch_failure", 0), r["crash_classes"].get("timeout", 0),
                              r["crash_classes"].get("script_exception", 0), r["crash_classes"].get("other", 0),
                              ", ".join(f"{k}x{v}" for k, v in r["crash_exit_codes"].items())] for r in sorted(crashers, key=lambda r: -r["crashes"])[:top * 2]],
                            note="Crashes are non-blocking hook errors, classed from the exit code and a keyword read from stderr; stderr text is never printed.",
                            numeric=[2, 3, 4, 5, 6]))
    secs = [Section("Hook cost and health", lines, tables)]
    if config is not None:
        secs.append(config_section(config, top))
    return secs


def guard_sections(g: dict, top: int) -> List[Section]:
    o = g["overall"]
    if not o["blocks"]:
        return [Section("Guard compliance after a hook block", ["No hook block with a recorded result was found, so no reaction can be read."])]
    def row(d):
        return [d["name"], d["blocks"], d["verbatim"], d["narrowed"], d["changed_form"], d["abandoned"], d["unknown"], d["followed_guard"],
                _pct(d["followed_guard"], d["blocks"], 0)]
    lines = [
        f"{o['blocks']} hook blocks. {o['followed_guard']} ({_pct(o['followed_guard'], o['blocks'])}) were followed by a narrowed call or a changed form that was not "
        f"blocked again: that is the guard working. {o['verbatim']} ({_pct(o['verbatim'], o['blocks'])}) were followed by the same call again"
        f" ({o['verbatim_as_the_next_call']} of them as the very next call; {o['verbatim_then_succeeded']} then went through); "
        f"{o['abandoned']} abandoned; {o['unknown']} unreadable.",
        g["rules"]]
    heads = ["hook", "blocks", "same call again", "narrowed", "changed form", "abandoned", "unknown", "followed the guard", "share"]
    tables = [Table(heads, [row({**g["overall"], "name": "all blocks"})] + [row(d) for d in g["by_hook"][:top * 2]], numeric=list(range(1, 9)))]
    if g["by_tool"]:
        tables.append(Table(["blocked tool"] + heads[1:], [row(d) for d in g["by_tool"]], numeric=list(range(1, 9))))
    return [Section("Guard compliance after a hook block", lines, tables)]


def _entries(n: int) -> str:
    return "1 entry has" if n == 1 else f"{n} entries have"


def config_section(c: dict, top: int) -> Section:
    lines = [
        f"{c['entries']} configured hook entries (one per command) read from the hooks configuration; only event, matcher and the command's program or "
        "script name are read, never the command line.",
        f"{_entries(c['dead_matchers'])} a tool matcher that names no tool offered or called in the scanned sessions; "
        f"{_entries(c['no_named_runs'])} no recorded run in the window by name"
        + (f" ({c['no_named_runs_possibly_unnamed']} of them could be among the {c['unnamed_runs_total']:,} runs recorded by position only)." if c["no_named_runs_possibly_unnamed"] else "."),
        f"Judged against {c['known_tools']} distinct tool names offered or called in the window, using today's configuration against the window's sessions: "
        "a hook added after the window shows no runs, and a tool the sessions never listed makes its matcher look dead.",
    ]
    return Section("Configured hooks: dead matchers and hooks that never ran", lines, [Table(
        ["event", "matcher", "hook", "tools matched", "named runs in window", "finding"],
        [[e["event"], e["matcher"] if e["matcher"] is not None else "", e["script"] or "(no name)", "-" if e["tools_matched"] is None else e["tools_matched"],
          e["named_runs"], e["finding"]] for e in c["rows"] if e["finding"] or True][: max(top * 3, 40)], numeric=[3, 4])])


# ----------------------------------------------------------------------------------------------
# Configuration check


_PLAIN_MATCHER = re.compile(r"^[\w\-|]+$")
TOOL_EVENTS = PER_CALL_EVENTS + ("PermissionRequest",)


def read_hooks_config(data) -> List[dict]:
    """Event, matcher and command basename of every configured hook. Accepts a settings file (with a ``hooks`` key) or the
    hooks block itself. Command lines are reduced to a program or script name at once and never kept."""
    from agent_release_witness.traces.error_classes import script_name

    block = data.get("hooks") if isinstance(data, dict) and isinstance(data.get("hooks"), dict) else data
    if not isinstance(block, dict):
        raise ValueError("The hooks configuration is not a JSON object.")
    entries = []
    for event, groups in block.items():
        if not isinstance(event, str) or not isinstance(groups, list):
            continue
        for group in groups:
            if not isinstance(group, dict):
                continue
            matcher = group.get("matcher") if isinstance(group.get("matcher"), str) else None
            hooks = group.get("hooks") if isinstance(group.get("hooks"), list) else []
            for hook in hooks:
                if isinstance(hook, dict):
                    cmd = hook.get("command")
                    entries.append({"event": event[:40], "matcher": matcher[:200] if matcher is not None else None,
                                    "script": script_name(cmd if isinstance(cmd, str) else None)})
    return entries


def matcher_matches(matcher: Optional[str], tool: str) -> bool:
    if matcher in (None, "", "*"):
        return True
    if _PLAIN_MATCHER.match(matcher):
        return tool in matcher.split("|")
    try:
        return re.fullmatch(matcher, tool) is not None
    except re.error:
        return matcher == tool


def check_config(entries: List[dict], tally: HookTally, called_tools: Iterable[str]) -> dict:
    known = set(tally.known_tools) | set(called_tools)
    rows = []
    dead = no_runs = possibly = 0
    for e in entries:
        key = block_key(e["script"])
        named = tally.runs_by_event_key.get((e["event"], key), 0) if key else 0
        tools_matched = None
        finding = ""
        if e["event"] in TOOL_EVENTS:
            tools_matched = sum(1 for t in known if matcher_matches(e["matcher"], t))
            if tools_matched == 0 and known:
                finding = "matcher names no tool offered or called in the scanned sessions"
                dead += 1
        if not named and e["script"]:
            unnamed = tally.unnamed_by_event.get(e["event"], 0)
            no_runs += 1
            if unnamed:
                possibly += 1
                finding = (finding + "; " if finding else "") + "no run recorded by name (may be among the runs recorded by position)"
            else:
                finding = (finding + "; " if finding else "") + "no run recorded in the window"
        rows.append({**e, "tools_matched": tools_matched, "named_runs": named, "finding": finding})
    return {"entries": len(entries), "dead_matchers": dead, "no_named_runs": no_runs, "no_named_runs_possibly_unnamed": possibly,
            "unnamed_runs_total": sum(tally.unnamed_by_event.values()), "known_tools": len(known), "rows": rows,
            "note": "A matcher is judged only on tool events (PreToolUse, PostToolUse, PostToolUseFailure, PermissionRequest); matchers on other events are not tool names. "
                    "An empty matcher or * matches every tool. Matching follows the harness: a name list joined by | or a regular expression matched against the whole name."}
