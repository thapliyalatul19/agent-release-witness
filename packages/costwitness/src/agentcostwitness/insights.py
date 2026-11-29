# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Session insights: what the transcripts say about context, cache, start cost, sub-agents, results and waiting.

Counts and lengths only. No prompt, argument or result text is read, kept or printed.

Every rule below states its assumption in the output. The cost weights are a documented default, not a
provider fact. Savings named here are ceilings read off the recorded counters, never measurements: they
assume the same work could have been done with that part of the context or cache left out.

Unit. A *thread* is one conversation context: the main thread of a session, or one sub-agent. Context,
cache lifetime and rewrite checks are made per thread, because an interleaved sub-agent call would otherwise
look like a context drop or a cache break. A *session* in a count is a main thread.

Quiet time (see ``quiet.py``) is removed from tool-wait durations and from wall time. It is deliberately NOT
removed when a gap is compared with a cache lifetime: the provider's cache expires on clock time whether or
not the machine slept. Cache gaps are classified on raw time, and the tokens that arrived after a gap that
contained quiet time are reported next to them.
"""

from __future__ import annotations

import textwrap
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any

from agent_release_witness.traces.session_facts import (FLAG_NAMES, MAIN, NO_VALUE, CATEGORY_POLL, CATEGORY_SHELL,
                                                        SessionFacts, ThreadFacts)

from .insight_options import InsightOptions
from .quiet import QuietTime
from .scan import SideScan

# A drop in context only counts as a possible clear or compaction when the earlier call was at least this large.
DROP_FLOOR_TOKENS = 120_000
WRAP_COLUMNS = 118
CALL_BUCKETS = ((0, 1_000, "under 1k"), (1_000, 10_000, "1k to 10k"), (10_000, 30_000, "10k to 30k"),
                (30_000, 100_000, "30k to 100k"), (100_000, 1 << 62, "100k and over"))
WAIT_CATEGORY_LABELS = {CATEGORY_POLL: "sleep or poll loop", CATEGORY_SHELL: "other shell command",
                        "other_tool": "other tool"}
CEILING_NOTE = ("Any saving named here is a ceiling read off the recorded counters, not a measurement: it assumes the "
                "work could have been done without that context or cache, and compaction itself costs tokens and may lose detail.")


@dataclass
class ThreadAnalysis:
    is_main: bool
    calls: int = 0
    peak: int = 0
    calls_above: int = 0
    read_above: int = 0
    read_total: int = 0
    drops: int = 0
    compactions: int = 0
    input_side: int = 0
    out_total: int = 0
    weighted: float = 0.0
    start_ctx: int | None = None
    first_write: int | None = None
    write_total: int = 0
    w5: int = 0
    w1: int = 0
    unsplit: int = 0
    split_calls: int = 0
    benefit: int = 0
    benefit_quiet: int = 0
    unread_expired: int = 0
    unread_end: int = 0
    rewrites: list = field(default_factory=list)  # (tokens, causes) inside the lifetime
    idle_rewrite: int = 0
    idle_rewrite_quiet: int = 0
    carried_tokens: float = 0.0
    final_chars: int | None = None
    ended_error: bool | None = None
    refusal: bool = False


@dataclass
class RunAnalysis:
    threads: list
    wall_raw_ms: float | None
    wall_active_ms: float | None
    waits: list  # (tool, category, raw_s, adjusted_s)


def analyse_thread(thread: ThreadFacts, quiet: QuietTime, o: InsightOptions) -> ThreadAnalysis:
    n = thread.calls
    w = o.weights
    short, long_ = o.cache_ttl_short_s, o.cache_ttl_long_s
    a = ThreadAnalysis(is_main=thread.agent is MAIN, calls=n)
    a.compactions = max(thread.compact_records, thread.summary_records)
    a.final_chars = thread.last_text_chars
    a.ended_error = thread.last_result_error
    a.refusal = thread.last_stop == "refusal"
    prev_ctx = None
    for i in range(n):
        plain, write, read, out = thread.plain[i], thread.write[i], thread.read[i], thread.out[i]
        w5, w1 = thread.write_5m[i], thread.write_1h[i]
        split = w5 != NO_VALUE and w1 != NO_VALUE
        ctx = thread.context(i)
        if ctx is not None:
            a.peak = max(a.peak, ctx)
            a.input_side += ctx
            if prev_ctx is not None and prev_ctx >= DROP_FLOOR_TOKENS and ctx < prev_ctx / 2:
                a.drops += 1
            prev_ctx = ctx
            if ctx >= o.context_threshold:
                a.calls_above += 1
                a.read_above += read
        if i == 0:
            a.start_ctx = ctx
            a.first_write = None if write == NO_VALUE else write
        if read != NO_VALUE:
            a.read_total += read
            a.carried_tokens += min(thread.carried_chars[i] / o.chars_per_token, read)
        if out != NO_VALUE:
            a.out_total += out
        cost = 0.0
        if plain != NO_VALUE:
            cost += plain * w.input
        if write != NO_VALUE:
            a.write_total += write
            if split:
                a.split_calls += 1
                a.w5 += w5
                a.w1 += w1
                cost += w5 * w.write_5m + w1 * w.write_1h + max(write - w5 - w1, 0) * w.write_5m
            else:
                a.unsplit += write
                cost += write * w.write_5m
        if read != NO_VALUE:
            cost += read * w.read
        if out != NO_VALUE:
            cost += out * w.output
        a.weighted += cost
        # Gap to the previous call, on raw time. The quiet-time overlap is kept beside it, never subtracted.
        gap = overlap = None
        if i > 0 and thread.ts[i] != NO_VALUE and thread.ts_end[i - 1] != NO_VALUE and thread.ts[i] >= thread.ts_end[i - 1]:
            gap = (thread.ts[i] - thread.ts_end[i - 1]) / 1e9
            overlap = quiet.overlap_s(thread.ts_end[i - 1], thread.ts[i])
            previous_long = thread.write_1h[i - 1] not in (NO_VALUE, 0)
            if previous_long and short < gap <= long_ and read != NO_VALUE:
                a.benefit += read
                if overlap > 0:
                    a.benefit_quiet += read
        # Written and not read again: the next call came after the lifetime of that write, or there is none.
        if write != NO_VALUE:
            if i == n - 1:
                a.unread_end += write
            elif thread.ts[i + 1] != NO_VALUE and thread.ts_end[i] != NO_VALUE and thread.ts[i + 1] >= thread.ts_end[i]:
                gap_next = (thread.ts[i + 1] - thread.ts_end[i]) / 1e9
                if split:
                    a.unread_expired += (w5 if gap_next > short else 0) + (w1 if gap_next > long_ else 0)
                elif gap_next > short:
                    a.unread_expired += write
        # A large write that follows a recent call: the prefix cached by the previous call was written again.
        if i > 0 and gap is not None and write != NO_VALUE and read != NO_VALUE:
            prefix = thread.context(i - 1)
            if prefix is not None:
                rewritten = max(0, min(write, prefix - read))
                previous_ttl = long_ if max(thread.write_1h[i - 1], 0) > max(thread.write_5m[i - 1], 0) else short
                if gap > previous_ttl:
                    a.idle_rewrite += rewritten
                    if overlap and overlap > 0:
                        a.idle_rewrite_quiet += rewritten
                elif rewritten >= o.min_rewrite_tokens:
                    causes = [name for bit, name in FLAG_NAMES.items() if thread.flags[i] & bit]
                    if thread.models[i] != thread.models[i - 1]:
                        causes.append("model switch")
                    if previous_ttl == long_ and gap > short:
                        causes.append("gap past the short lifetime")
                    a.rewrites.append((rewritten, tuple(causes) or ("none recorded",)))
    return a


def analyse_run(row, quiet: QuietTime, o: InsightOptions) -> RunAnalysis | None:
    facts: SessionFacts | None = row.facts
    if facts is None:
        return None
    threads = [analyse_thread(t, quiet, o) for t in facts.threads.values() if t.calls]
    raw_ms = row.wall_ms
    active_ms = None
    if raw_ms is not None and row.start_ns is not None and row.end_ns is not None:
        active_ms = max(0.0, raw_ms - quiet.overlap_s(row.start_ns, row.end_ns) * 1000)
    waits = []
    for item in facts.waits:
        raw = (item.end_ns - item.start_ns) / 1e9
        waits.append((item.tool, item.category, raw, quiet.adjusted_s(item.start_ns, item.end_ns)))
    return RunAnalysis(threads, raw_ms, active_ms, waits)


def run_measurements(row, analysis: RunAnalysis, o: InsightOptions) -> dict[str, int | None]:
    """The per-run numbers ``compare`` can budget. A part the transcript does not record stays None."""
    facts: SessionFacts = row.facts
    main = next((t for t in analysis.threads if t.is_main), None)
    split_calls = sum(t.split_calls for t in analysis.threads)
    sub_calls = [t for t in analysis.threads if not t.is_main]
    adjusted = [adj for _, _, _, adj in analysis.waits if adj >= o.wait_threshold_s]
    return {
        "peak_context_tokens": main.peak if main is not None and main.peak > 0 else None,
        "cache_read_above_threshold": sum(t.read_above for t in analysis.threads) if analysis.threads else None,
        "cache_write_long_tokens": sum(t.w1 for t in analysis.threads) if split_calls else None,
        "cache_write_unread_tokens": sum(t.unread_expired + t.unread_end for t in analysis.threads) if analysis.threads else None,
        "cache_rewrite_tokens": sum(sum(tokens for tokens, _ in t.rewrites) for t in analysis.threads) if analysis.threads else None,
        "sub_agent_input_tokens": sum(t.input_side for t in sub_calls),
        "tool_result_chars": sum(sum(stats.sizes) for stats in facts.tools.values()),
        "tool_wait_ms": int(round(sum(adjusted) * 1000)),
        "active_wall_time_ms": int(round(analysis.wall_active_ms)) if analysis.wall_active_ms is not None else None,
    }


def finalize(scan: SideScan, o: InsightOptions) -> None:
    """After a side is read: settle quiet time, analyse every run once, and set the per-run measurements."""
    quiet = scan.quiet
    if quiet is None:
        return
    quiet.finish()
    for row in scan.rows:
        analysis = analyse_run(row, quiet, o)
        row.insight = analysis
        if analysis is not None:
            row.run.metrics.update(run_measurements(row, analysis, o))


# --------------------------------------------------------------------------------------------------
# Reports
# --------------------------------------------------------------------------------------------------

def _q(values: list, fraction: float):
    if not values:
        return None
    ordered = sorted(values)
    index = (len(ordered) - 1) * fraction
    lo = int(index)
    hi = min(lo + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (index - lo)


def _share(part: float, whole: float):
    return (part / whole) if whole else None


def _spread(values: list) -> dict[str, Any]:
    return {"n": len(values), "p10": _q(values, 0.1), "median": _q(values, 0.5), "p90": _q(values, 0.9),
            "max": max(values) if values else None}


def _pressure(items: list[ThreadAnalysis]) -> dict[str, int]:
    above = [t for t in items if t.calls_above > 0]
    return {"threads": len(items), "reached_threshold": len(above),
            "compacted_by_record": sum(1 for t in items if t.compactions),
            "dropped_over_half": sum(1 for t in items if t.drops),
            "reached_and_compacted_by_record": sum(1 for t in above if t.compactions),
            "reached_and_dropped_over_half": sum(1 for t in above if t.drops),
            "reached_and_never_compacted_or_dropped": sum(1 for t in above if not t.compactions and not t.drops)}


def _class_of(row, o: InsightOptions, show: bool, alias) -> str:
    main = row.facts.main if row.facts is not None else None
    if main is not None and main.calls <= o.short_session_calls:
        return f"short sessions (<= {o.short_session_calls} model calls)"
    return "entry point " + alias(row.entrypoint, "entrypoint", show)


def build_report(scan: SideScan, o: InsightOptions, *, show_labels: bool = True, top: int | None = None) -> dict[str, Any]:
    from .summary import _alias  # summary imports this module lazily; the helper lives there

    quiet = scan.quiet.finish() if scan.quiet is not None else None
    rows = [r for r in scan.rows if getattr(r, "insight", None) is not None]
    without = len(scan.rows) - len(rows)
    top_n = o.top if top is None else top
    w = o.weights
    report: dict[str, Any] = {
        "scope": {"runs_with_facts": len(rows), "runs_without_facts": without,
                  "note": "Insights read Claude Code session transcripts. Codex rollouts and OpenTelemetry exports carry "
                          "no cache lifetime, compaction or tool-result sizes, so they are not analysed here."
                  if without else "All selected runs are Claude Code session transcripts."},
        "assumptions": {**o.as_dict(), "cost_weights_line": w.line(),
                        "sleep_or_poll_rule": "a shell command that mentions sleep, until, while, wait-process, timeout /t, watch or poll; "
                                              "only this category label is kept, never the command",
                        "token_estimate_rule": f"text length in characters divided by {o.chars_per_token:g}",
                        "unit": "a thread is one conversation context: a main thread or one sub-agent; a session is a main thread"},
        "quiet_time": quiet.describe((scan.filters.since_ns, scan.filters.until_ns)) if quiet is not None else None}
    # Files rejected by project or entry point are never opened, and a sample stops reading early: their activity is not seen.
    # Files rejected by model or call count are still read for their record times.
    hides_activity = scan.filters.projects or scan.filters.entrypoints or scan.sample_info
    if quiet is not None and hides_activity:
        report["quiet_time"]["caution"] = ("A filter or sample left files out of this scan, so activity in those files is not "
                                           "seen and quiet time may be overstated.")
    sessions, subs, everything = [], [], []
    for row in rows:
        for t in row.insight.threads:
            everything.append(t)
            (sessions if t.is_main else subs).append(t)

    # 1. Context pressure --------------------------------------------------------------------------
    cr_total = sum(t.read_total for t in everything)
    cr_above = sum(t.read_above for t in everything)
    weighted_total = sum(t.weighted for t in everything)
    never = []
    for row in rows:
        main = next((t for t in row.insight.threads if t.is_main), None)
        if main is not None and main.calls_above and not main.compactions and not main.drops:
            never.append((main.read_above, row, main))
    never.sort(key=lambda item: -item[0])
    pressure = {
        "threshold_tokens": o.context_threshold,
        "context_per_call": "plain input + cache write + cache read of one model call",
        "sessions": _pressure(sessions), "sub_agent_threads": _pressure(subs), "all_threads": _pressure(everything),
        "compaction_records": sum(t.compactions for t in everything),
        "calls": {"total": sum(t.calls for t in everything), "above_threshold": sum(t.calls_above for t in everything)},
        "cache_read_tokens": {"total": cr_total, "on_calls_above_threshold": cr_above, "share_above": _share(cr_above, cr_total)},
        "ceiling": {"share_of_cache_read_tokens": _share(cr_above, cr_total),
                    "share_of_weighted_cost": _share(cr_above * w.read, weighted_total), "kind": "ceiling_not_measurement"},
        "drop_rule": f"a call whose context is under half of the previous call's, when that one was at least {DROP_FLOOR_TOKENS:,} tokens",
        "finding": None,
        "top_sessions": [{"session": row.session, "project": _alias(row.project, "project", show_labels),
                          "peak_context_tokens": main.peak, "calls_above_threshold": main.calls_above,
                          "cache_read_tokens_above_threshold": main.read_above}
                         for _, row, main in never[:top_n]],
        "note": CEILING_NOTE}
    if never:
        pressure["finding"] = (f"{len(never)} session(s) reached {o.context_threshold:,} tokens of context and never compacted "
                               f"or dropped context by more than half.")
    report["context_pressure"] = pressure

    # 2. Cache lifetime -----------------------------------------------------------------------------
    classes: dict[str, dict[str, float]] = defaultdict(lambda: Counter())
    total = Counter()
    cause_events: Counter = Counter()
    cause_tokens: Counter = Counter()
    for row in rows:
        name = _class_of(row, o, show_labels, _alias)
        classes[name]["runs"] += 1
        total["runs"] += 1
        for t in row.insight.threads:
            for target in (classes[name], total):
                target["calls"] += t.calls
                target["write_total"] += t.write_total
                target["w1"] += t.w1
                target["w5"] += t.w5
                target["unsplit"] += t.unsplit
                target["benefit"] += t.benefit
                target["benefit_quiet"] += t.benefit_quiet
                target["unread_expired"] += t.unread_expired
                target["unread_end"] += t.unread_end
                target["rewrite_tokens"] += sum(tokens for tokens, _ in t.rewrites)
                target["rewrite_events"] += len(t.rewrites)
                target["idle_rewrite"] += t.idle_rewrite
                target["idle_rewrite_quiet"] += t.idle_rewrite_quiet
            for tokens, causes in t.rewrites:
                for cause in causes:
                    cause_events[cause] += 1
                    cause_tokens[cause] += tokens

    def lifetime_row(label: str, c: Counter) -> dict[str, Any]:
        premium = (w.write_1h - w.write_5m) * c["w1"]
        benefit = (w.write_5m - w.read) * c["benefit"]
        return {"class": label, "runs": c["runs"], "model_calls": c["calls"], "cache_write_tokens": c["write_total"],
                "written_at_long_lifetime": c["w1"], "written_at_short_lifetime": c["w5"], "written_without_split": c["unsplit"],
                "reads_in_the_long_lifetime_window": c["benefit"], "of_which_after_a_gap_containing_quiet_time": c["benefit_quiet"],
                "premium_units": premium, "benefit_units": benefit, "premium_exceeds_benefit": bool(c["w1"]) and premium > benefit,
                "written_and_not_read_again": c["unread_expired"] + c["unread_end"],
                "of_which_by_the_last_call_of_a_thread": c["unread_end"],
                "share_of_writes_not_read_again": _share(c["unread_expired"] + c["unread_end"], c["write_total"])}

    rows_by_class = [lifetime_row(name, c) for name, c in sorted(classes.items(), key=lambda kv: -kv[1]["write_total"])]
    report["cache_lifetime"] = {
        "rule": ("Premium = (long write weight - short write weight) x tokens written at the long lifetime. "
                 "Benefit = (short write weight - read weight) x cache-read tokens on calls that arrived after more than the short "
                 "lifetime and within the long lifetime of a call that wrote at the long lifetime. The long lifetime pays only when "
                 "benefit exceeds premium."),
        "weights": w.as_dict(), "weights_note": "documented default, not a provider fact; override with --cost-weights",
        "gap_basis": "raw clock time between the end of one call and the start of the next in the same thread; quiet time is not "
                     "removed, because the cache expires on clock time",
        "lifetimes_seconds": {"short": o.cache_ttl_short_s, "long": o.cache_ttl_long_s},
        "classes": rows_by_class, "all": lifetime_row("all selected runs", total),
        "not_read_again_rule": "written by a call whose next call in the thread came after the lifetime of that write, or that has no next call",
        "mid_session_rewrites": {
            "rule": (f"a call with a write of at least {o.min_rewrite_tokens:,} tokens that re-writes prefix tokens the previous call "
                     "had cached, arriving within the lifetime of that call's write; the cause listed is only what the transcript "
                     "shows between the two calls"),
            "events": total["rewrite_events"], "tokens": total["rewrite_tokens"],
            "share_of_cache_writes": _share(total["rewrite_tokens"], total["write_total"]),
            "by_cause": [{"cause": k, "events": cause_events[k], "tokens": v} for k, v in cause_tokens.most_common()],
            "cause_note": "one event can show several causes, so cause rows add up to more than the total",
            "rewritten_after_idle_gap_tokens": total["idle_rewrite"],
            "rewritten_after_idle_gap_share": _share(total["idle_rewrite"], total["write_total"]),
            "of_which_gap_contained_quiet_time": total["idle_rewrite_quiet"]}}

    # 3. Session-start cost -------------------------------------------------------------------------
    first_all = [t.first_write for t in everything if t.first_write is not None]
    first_main = [t.first_write for t in sessions if t.first_write is not None]
    first_sub = [t.first_write for t in subs if t.first_write is not None]
    all_writes = sum(t.write_total for t in everything)
    short_threads = [t for t in everything if t.calls <= o.short_session_calls]
    short_sessions = [t for t in sessions if t.calls <= o.short_session_calls]
    blocks: dict[str, list] = defaultdict(list)
    for row in rows:
        for kind, chars in row.facts.start_blocks.items():
            blocks[kind].append(chars)
    block_rows = []
    for kind, values in sorted(blocks.items(), key=lambda kv: -(_q(kv[1], 0.5) or 0)):
        median = _q(values, 0.5)
        block_rows.append({"block": kind, "sessions": len(values), "share_of_sessions": _share(len(values), len(rows)),
                           "chars_median": median, "chars_p90": _q(values, 0.9),
                           "estimated_tokens_median": median / o.chars_per_token if median is not None else None})
    report["session_start"] = {
        "first_call_cache_write": {"all_threads": _spread(first_all), "main_threads": _spread(first_main), "sub_agent_threads": _spread(first_sub),
                                   "tokens_on_first_calls": sum(first_all), "share_of_all_cache_writes": _share(sum(first_all), all_writes)},
        "short_sessions": {"max_model_calls": o.short_session_calls, "threads": len(short_threads), "sessions": len(short_sessions),
                           "cache_write_tokens_threads": sum(t.write_total for t in short_threads),
                           "share_of_all_cache_writes_threads": _share(sum(t.write_total for t in short_threads), all_writes),
                           "cache_write_tokens_sessions": sum(t.write_total for t in short_sessions),
                           "share_of_all_cache_writes_sessions": _share(sum(t.write_total for t in short_sessions), all_writes)},
        "cache_write_tokens_all": all_writes,
        "always_loaded_blocks": block_rows,
        "block_rule": ("Blocks the main thread records before its first model call, measured as the length of the text that was "
                       "rendered into the conversation (or, for the tool and system lists, the serialised size of the request shape). "
                       "Bookkeeping snapshot records are excluded. Tokens are estimated as characters / %g; a rule of thumb, not a "
                       "tokenizer." % o.chars_per_token)}

    # 4. Sub-agent value ----------------------------------------------------------------------------
    sub_runs = [t for t in subs]
    sub_pairs = [(t, row) for row in rows for t in row.insight.threads if not t.is_main]
    parent_rows = []
    for row in rows:
        threads = row.insight.threads
        sub = [t for t in threads if not t.is_main]
        if sub:
            parent_rows.append((sum(t.weighted for t in threads if t.is_main), sum(t.weighted for t in sub)))
    finals = [t.final_chars for t in sub_runs if t.final_chars is not None]
    dispatch_calls = sum(r.facts.dispatch_calls for r in rows)
    dispatch_errors = sum(r.facts.dispatch_errors for r in rows)
    dispatch_async = sum(r.facts.dispatch_async for r in rows)
    report["sub_agents"] = {
        "runs": len(sub_runs),
        "starting_context_tokens": _spread([t.start_ctx for t in sub_runs if t.start_ctx is not None]),
        "input_side_tokens_per_run": _spread([t.input_side for t in sub_runs]),
        "input_side_tokens_total": sum(t.input_side for t in sub_runs),
        "share_of_all_input_side_tokens": _share(sum(t.input_side for t in sub_runs), sum(t.input_side for t in everything)),
        "weighted_cost_per_run": _spread([t.weighted for t in sub_runs]),
        "final_answer_chars": {**_spread(finals), "under_200": sum(1 for x in finals if x < 200), "none": len(sub_runs) - len(finals)},
        "ended_on_tool_error": sum(1 for t in sub_runs if t.ended_error),
        "ended_on_refusal": sum(1 for t in sub_runs if t.refusal),
        "parent_sessions_with_sub_agents": len(parent_rows),
        "parents_outspent_by_sub_agents": sum(1 for p, s in parent_rows if s > p),
        "sub_agent_weighted_cost": sum(s for _, s in parent_rows), "parent_weighted_cost": sum(p for p, _ in parent_rows),
        "dispatch": {"calls": dispatch_calls, "errors": dispatch_errors, "error_rate": _share(dispatch_errors, dispatch_calls),
                     "asynchronous": dispatch_async},
        "most_expensive_runs": [
            {"session": row.session, "project": _alias(row.project, "project", show_labels), "model_calls": t.calls,
             "starting_context_tokens": t.start_ctx, "input_side_tokens": t.input_side, "weighted_cost": t.weighted,
             "final_answer_chars": t.final_chars, "ended_on": "refusal" if t.refusal else "tool error" if t.ended_error else "text or other"}
            for t, row in sorted(sub_pairs, key=lambda pair: -pair[0].weighted)[:top_n]],
        "weights_note": w.line(),
        "async_note": "An agent started asynchronously returns its text later, so the length of the dispatch result is not the length of the answer; "
                      "the final answer length here is the last text of the sub-agent's own transcript."}

    # 5. Results carried as context -----------------------------------------------------------------
    by_tool: dict[str, Counter] = {}
    sizes: dict[str, list] = defaultdict(list)
    buckets: Counter = Counter()
    bucket_chars: Counter = Counter()
    for row in rows:
        for name, stats in row.facts.tools.items():
            c = by_tool.setdefault(name, Counter())
            c["n"] += len(stats.sizes)
            c["chars"] += sum(stats.sizes)
            c["errors"] += stats.errors
            c["truncated"] += stats.truncated
            c["missing"] += stats.results_missing
            sizes[name].extend(stats.sizes)
            for size in stats.sizes:
                for lo, hi, label in CALL_BUCKETS:
                    if lo <= size < hi:
                        buckets[label] += 1
                        bucket_chars[label] += size
                        break
    tool_rows = []
    for name, c in sorted(by_tool.items(), key=lambda kv: -kv[1]["chars"]):
        values = sizes[name]
        tool_rows.append({"tool": _alias(name, "tool", show_labels), "results": c["n"], "total_chars": c["chars"], "p50": _q(values, 0.5), "p90": _q(values, 0.9),
                          "p99": _q(values, 0.99), "max": max(values) if values else None, "errors": c["errors"],
                          "truncated_by_harness": c["truncated"], "no_result_recorded": c["missing"]})
    carried = sum(t.carried_tokens for t in everything)
    total_results = sum(c["n"] for c in by_tool.values())
    report["tool_results"] = {
        "results": total_results, "total_chars": sum(c["chars"] for c in by_tool.values()),
        "by_tool": tool_rows,
        "size_bands": [{"band": label, "results": buckets[label], "chars": bucket_chars[label]} for _, _, label in CALL_BUCKETS],
        "truncated_by_harness": sum(c["truncated"] for c in by_tool.values()),
        "truncation_rule": "a result that starts with the harness's persisted-output marker or a 'N lines truncated' marker; the full text is stored elsewhere and only a preview is in the conversation",
        "estimated_cache_read_tokens_that_are_tool_results": carried,
        "estimated_share_of_cache_read_tokens": _share(carried, cr_total),
        "estimate_rule": (f"For each model call, the tool-result characters that entered the thread before the previous call and were not "
                          f"compacted away, divided by {o.chars_per_token:g}, capped at that call's cache-read tokens. Images and "
                          "thinking text are not counted. An estimate of the order of magnitude, not a measurement.")}

    # 6. Waiting inside turns -----------------------------------------------------------------------
    waits = [x for row in rows for x in row.insight.waits]
    kept = [x for x in waits if x[3] >= o.wait_threshold_s]
    cat_rows = []
    for cat in (CATEGORY_POLL, CATEGORY_SHELL, "other_tool"):
        sel = [x for x in kept if x[1] == cat]
        cat_rows.append({"category": WAIT_CATEGORY_LABELS[cat], "calls": len(sel), "hours_adjusted": sum(x[3] for x in sel) / 3600})
    tool_wait = Counter()
    tool_wait_n = Counter()
    for tool, _, _, adj in kept:
        tool_wait[tool] += adj
        tool_wait_n[tool] += 1
    spanned = [x for x in waits if x[2] - x[3] > 60]
    report["tool_waits"] = {
        "threshold_seconds": o.wait_threshold_s,
        "calls_at_least_threshold_raw": len(waits), "hours_raw": sum(x[2] for x in waits) / 3600,
        "calls_at_least_threshold_after_quiet_removed": len(kept), "hours_after_quiet_removed": sum(x[3] for x in kept) / 3600,
        "calls_that_contained_quiet_time": len(spanned), "quiet_hours_removed": sum(x[2] - x[3] for x in waits) / 3600,
        "by_category": cat_rows,
        "by_tool": [{"tool": _alias(k, "tool", show_labels), "calls": tool_wait_n[k], "hours_adjusted": v / 3600} for k, v in tool_wait.most_common(8)],
        "excluded": {"background_shell_calls": sum(r.facts.background_shell_calls for r in rows),
                     "agent_dispatch_calls": dispatch_calls},
        "rule": ("A tool call from the tool-use record to its result, in a thread, at least the threshold long after quiet time is removed. "
                 "Shell commands started in the background and agent dispatches are not waits inside the turn and are left out. "
                 "A shell command is labelled a sleep or poll loop from its text; only the label is kept. A permission prompt or a "
                 "question to the user is also a tool call, so human waiting is included.")}
    return report


# --------------------------------------------------------------------------------------------------
# Text
# --------------------------------------------------------------------------------------------------

def _num(value, digits: int = 1) -> str:
    if value is None:
        return "-"
    number = float(value)
    for limit, divisor, suffix in ((1e9, 1e9, "B"), (1e6, 1e6, "M"), (1e4, 1e3, "k")):
        if abs(number) >= limit:
            return f"{number / divisor:.{digits}f}{suffix}"
    return f"{number:,.0f}"


def _pct(value) -> str:
    return "-" if value is None else f"{value * 100:.1f}%"


def render_insights(report: dict[str, Any]) -> list[str]:
    from .summary import _table

    lines: list[str] = ["", "SESSION INSIGHTS (Claude Code transcripts; counts and lengths only, no text)"]

    def add(text: str) -> None:
        lines.extend(textwrap.wrap(text, WRAP_COLUMNS) or [""])

    scope = report["scope"]
    add(f"Runs analysed: {scope['runs_with_facts']:,}" + (f"; {scope['runs_without_facts']:,} run(s) without these records were not analysed." if scope["runs_without_facts"] else "."))
    if not scope["runs_with_facts"]:
        add(scope["note"])
        return lines
    a = report["assumptions"]
    add("Assumptions: " + a["cost_weights_line"] + f". Thresholds: context {a['context_threshold_tokens']:,} tokens, wait {a['wait_threshold_seconds']:g} s, "
                 f"cache lifetimes {a['cache_lifetime_short_seconds']:g} s and {a['cache_lifetime_long_seconds']:g} s, tokens estimated from text at {a['chars_per_token']:g} characters per token.")
    q = report["quiet_time"]
    if q["enabled"]:
        add(f"Quiet time: {q['quiet_hours']:.1f} of {q['observed_hours']:.1f} observed hours ({_pct(q['quiet_share'])}) in {q['quiet_spans']:,} span(s) "
                     f"with no record from any scanned session for {q['min_gap_minutes']:g} minutes or more; removed from tool-wait and wall-time durations (raw and adjusted are both shown). "
                     f"Longest {q['longest_quiet_hours']:.1f} h.")
        if q.get("caution"):
            add("Caution: " + q["caution"])
    else:
        add("Quiet time: removal is off (--quiet-gap 0); durations are raw.")

    p = report["context_pressure"]
    lines += ["", f"Context pressure (threshold {p['threshold_tokens']:,} tokens per call; context = plain input + cache write + cache read)"]
    heads = ["Unit", "Threads", "Reached", "Compacted", "Dropped >1/2", "Reached, compacted", "Reached, never compacted or dropped"]
    table = []
    for label, key in (("sessions (main)", "sessions"), ("sub-agents", "sub_agent_threads"), ("all threads", "all_threads")):
        s = p[key]
        table.append([label, f"{s['threads']:,}", f"{s['reached_threshold']:,}", f"{s['compacted_by_record']:,}", f"{s['dropped_over_half']:,}",
                      f"{s['reached_and_compacted_by_record']:,}", f"{s['reached_and_never_compacted_or_dropped']:,}"])
    lines += _table(heads, table)
    cr = p["cache_read_tokens"]
    add(f"Compaction records: {p['compaction_records']:,}. Calls above the threshold: {p['calls']['above_threshold']:,} of {p['calls']['total']:,}, "
                 f"carrying {_num(cr['on_calls_above_threshold'])} of {_num(cr['total'])} cache-read tokens ({_pct(cr['share_above'])}).")
    add(f"Ceiling, not a measurement: those cache reads are {_pct(p['ceiling']['share_of_weighted_cost'])} of weighted cost at the weights above. "
                 f"Drop rule: {p['drop_rule']}.")
    if p["finding"]:
        add("FINDING: " + p["finding"])
        if p["top_sessions"]:
            lines += _table(["Session", "Project", "Peak context", "Calls above", "Cache read above"],
                            [[t["session"] or "-", t["project"][:28], _num(t["peak_context_tokens"]), f"{t['calls_above_threshold']:,}", _num(t["cache_read_tokens_above_threshold"])] for t in p["top_sessions"]])
    add(p["note"])

    c = report["cache_lifetime"]
    lines += ["", f"Cache lifetime (short {c['lifetimes_seconds']['short']:g} s, long {c['lifetimes_seconds']['long']:g} s; gaps on raw clock time)"]
    heads = ["Class", "Runs", "Written long", "Reads in window", "Premium", "Benefit", "Long pays?", "Not read again", "Of writes"]
    table = []
    for r in c["classes"] + [c["all"]]:
        table.append([r["class"][:34], f"{r['runs']:,}", _num(r["written_at_long_lifetime"]), _num(r["reads_in_the_long_lifetime_window"]),
                      _num(r["premium_units"]), _num(r["benefit_units"]), "NO" if r["premium_exceeds_benefit"] else ("yes" if r["written_at_long_lifetime"] else "-"),
                      _num(r["written_and_not_read_again"]), _pct(r["share_of_writes_not_read_again"])])
    lines += _table(heads, table)
    add("Premium and benefit are in units of one plain input token at the weights above. " + c["rule"])
    allr = c["all"]
    add(f"Reads in the long-lifetime window that followed a gap containing quiet time: {_num(allr['of_which_after_a_gap_containing_quiet_time'])} tokens "
                 f"(counted as benefit, because the cache expires on clock time). Written and not read again: {_num(allr['written_and_not_read_again'])} tokens, of which "
                 f"{_num(allr['of_which_by_the_last_call_of_a_thread'])} were written by the last call of a thread.")
    m = c["mid_session_rewrites"]
    add(f"Mid-session rewrites: {m['events']:,} event(s), {_num(m['tokens'])} tokens ({_pct(m['share_of_cache_writes'])} of cache writes); "
                 f"after an idle gap beyond the lifetime: {_num(m['rewritten_after_idle_gap_tokens'])} tokens ({_pct(m['rewritten_after_idle_gap_share'])}).")
    if m["by_cause"]:
        lines += _table(["Visible preceding cause", "Events", "Tokens"], [[x["cause"], f"{x['events']:,}", _num(x["tokens"])] for x in m["by_cause"]])
        add(m["cause_note"] + ".")

    s = report["session_start"]
    fw = s["first_call_cache_write"]
    lines += ["", "Session-start cost"]
    add(f"First-call cache writes: {_num(fw['tokens_on_first_calls'])} of {_num(s['cache_write_tokens_all'])} ({_pct(fw['share_of_all_cache_writes'])}); "
                 f"median per thread {_num(fw['all_threads']['median'])} (main {_num(fw['main_threads']['median'])}, sub-agent {_num(fw['sub_agent_threads']['median'])}).")
    sh = s["short_sessions"]
    add(f"Threads of {sh['max_model_calls']} or fewer model calls: {sh['threads']:,} write {_pct(sh['share_of_all_cache_writes_threads'])} of all cache writes "
                 f"({sh['sessions']:,} main sessions of that size: {_pct(sh['share_of_all_cache_writes_sessions'])}).")
    if s["always_loaded_blocks"]:
        lines += _table(["Always-loaded block", "Sessions", "Chars median", "Chars p90", "Est. tokens"],
                        [[b["block"], f"{b['sessions']:,}", _num(b["chars_median"]), _num(b["chars_p90"]), _num(b["estimated_tokens_median"])] for b in s["always_loaded_blocks"]])
    add(s["block_rule"])

    sub = report["sub_agents"]
    lines += ["", "Sub-agent value"]
    if sub["runs"]:
        add(f"{sub['runs']:,} sub-agent run(s): start at {_num(sub['starting_context_tokens']['median'])} tokens (median), {_num(sub['input_side_tokens_total'])} input-side tokens in all "
                     f"({_pct(sub['share_of_all_input_side_tokens'])} of the total), median {_num(sub['input_side_tokens_per_run']['median'])} per run, weighted cost median {_num(sub['weighted_cost_per_run']['median'])} units.")
        fa = sub["final_answer_chars"]
        add(f"Final answer length: median {_num(fa['median'])} characters; {fa['under_200']:,} under 200, {fa['none']:,} with no text. "
                     f"Ended on a tool error: {sub['ended_on_tool_error']:,}; on a refusal: {sub['ended_on_refusal']:,}.")
        add(f"Parent sessions with sub-agents: {sub['parent_sessions_with_sub_agents']:,}; sub-agents outspent the parent in {sub['parents_outspent_by_sub_agents']:,} "
                     f"({_num(sub['sub_agent_weighted_cost'])} against {_num(sub['parent_weighted_cost'])} weighted units).")
    else:
        add("No sub-agent runs in this selection.")
    if sub["most_expensive_runs"]:
        lines += _table(["Session", "Project", "Calls", "Start ctx", "Input-side", "Weighted", "Answer chars", "Ended on"],
                        [[r["session"] or "-", r["project"][:24], f"{r['model_calls']:,}", _num(r["starting_context_tokens"]), _num(r["input_side_tokens"]),
                          _num(r["weighted_cost"]), _num(r["final_answer_chars"]), r["ended_on"]] for r in sub["most_expensive_runs"]])
    d = sub["dispatch"]
    add(f"Dispatch: {d['calls']:,} call(s), {d['errors']:,} errored ({_pct(d['error_rate'])}), {d['asynchronous']:,} started asynchronously. " + sub["async_note"])

    t = report["tool_results"]
    lines += ["", f"Results carried as context ({t['results']:,} tool results, {_num(t['total_chars'])} characters)"]
    lines += _table(["Tool", "Results", "Total chars", "p50", "p90", "p99", "Max", "Errors", "Truncated"],
                    [[r["tool"][:34], f"{r['results']:,}", _num(r["total_chars"]), _num(r["p50"]), _num(r["p90"]), _num(r["p99"]), _num(r["max"]), f"{r['errors']:,}", f"{r['truncated_by_harness']:,}"] for r in t["by_tool"][:12]])
    add("Size bands: " + "; ".join(f"{b['band']} {b['results']:,}" for b in t["size_bands"]) + f". Truncated by the harness: {t['truncated_by_harness']:,}.")
    add(f"Estimated share of cache-read tokens that is tool-result text: {_pct(t['estimated_share_of_cache_read_tokens'])} ({_num(t['estimated_cache_read_tokens_that_are_tool_results'])} tokens). " + t["estimate_rule"])

    wt = report["tool_waits"]
    lines += ["", f"Waiting inside turns (tool calls of {wt['threshold_seconds']:g} s or more)"]
    add(f"Raw: {wt['calls_at_least_threshold_raw']:,} call(s), {wt['hours_raw']:.1f} h. After quiet time is removed: {wt['calls_at_least_threshold_after_quiet_removed']:,} call(s), "
                 f"{wt['hours_after_quiet_removed']:.1f} h; {wt['calls_that_contained_quiet_time']:,} call(s) contained quiet time ({wt['quiet_hours_removed']:.1f} h removed).")
    lines += _table(["Category", "Calls", "Hours (adjusted)"], [[r["category"], f"{r['calls']:,}", f"{r['hours_adjusted']:.1f}"] for r in wt["by_category"]])
    if wt["by_tool"]:
        add("By tool: " + "; ".join(f"{r['tool']} {r['calls']:,} call(s), {r['hours_adjusted']:.1f} h" for r in wt["by_tool"]) + ".")
    add(wt["rule"])
    return lines
