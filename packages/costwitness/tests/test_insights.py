# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Session insights: context pressure, cache lifetime, session start, sub-agents, tool results, waits, quiet time.

All fixtures are synthetic and written by hand (insight_fixtures.py). Expected numbers are worked out in each test.
"""

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from agentcostwitness.cli import main
from agentcostwitness.insight_options import CostWeights, InsightOptions
from agentcostwitness.model import InputError
from agentcostwitness.quiet import QuietTime
from agentcostwitness.scan import Filters, scan_side
from agentcostwitness.summary import render_summary, summarise
from insight_fixtures import ALL_MARKERS, COMMAND_MARKER, Session, sid, tool

SCHEMA = json.loads((Path(__file__).resolve().parents[1] / "docs" / "result.schema.json").read_text(encoding="utf-8"))
VALIDATOR = Draft202012Validator(SCHEMA, format_checker=FormatChecker())


def insights(tmp_path, **options):
    scan = scan_side([tmp_path], filters=Filters(), insights=InsightOptions(**options))
    return summarise(scan, top=10)["insights"], scan


def ctx_call(session, sec, mid, ctx, **extra):
    """A call whose context (plain + write + read) is exactly ``ctx``."""
    session.call(sec, mid, plain=2, write=1000, read=ctx - 1002, **extra)


# --------------------------------------------------------------------------------------------------
# Context pressure
# --------------------------------------------------------------------------------------------------

def test_context_pressure_counts_threads_compaction_drops_and_the_finding(tmp_path):
    a = Session(sid(1))
    for i, ctx in enumerate((100_000, 200_000, 260_000, 300_000)):
        ctx_call(a, 10 * i, f"a{i}", ctx)
    a.write(tmp_path)
    b = Session(sid(2))  # reaches 300k, then a compaction record, then 80k
    ctx_call(b, 0, "b0", 100_000)
    ctx_call(b, 10, "b1", 300_000)
    b.compact_boundary(15)
    ctx_call(b, 20, "b2", 80_000)
    b.write(tmp_path)
    c = Session(sid(3))  # context falls by more than half with no compaction record
    for i, ctx in enumerate((200_000, 300_000, 100_000)):
        ctx_call(c, 10 * i, f"c{i}", ctx)
    c.write(tmp_path)
    d = Session(sid(4))  # main thread climbs; a small sub-agent runs in between and must not look like a drop
    for i, ctx in enumerate((300_000, 310_000, 320_000)):
        ctx_call(d, 100 * i, f"d{i}", ctx)
    d.write(tmp_path)
    sub = Session(sid(4), sidechain=True, agent="agent-q")
    ctx_call(sub, 50, "q0", 20_000)
    ctx_call(sub, 150, "q1", 21_000)
    sub.write(tmp_path / sid(4) / "subagents", name="agent-q.jsonl")

    report, _ = insights(tmp_path)
    p = report["context_pressure"]
    assert p["threshold_tokens"] == 250_000
    assert p["sessions"] == {"threads": 4, "reached_threshold": 4, "compacted_by_record": 1, "dropped_over_half": 2,
                             "reached_and_compacted_by_record": 1, "reached_and_dropped_over_half": 2,
                             "reached_and_never_compacted_or_dropped": 2}
    assert p["sub_agent_threads"]["threads"] == 1 and p["sub_agent_threads"]["reached_threshold"] == 0
    assert p["sub_agent_threads"]["dropped_over_half"] == 0  # the interleaved sub-agent is its own thread
    assert p["compaction_records"] == 1
    assert p["calls"] == {"total": 4 + 3 + 3 + 3 + 2, "above_threshold": 2 + 1 + 1 + 3}
    above = sum(ctx - 1002 for ctx in (260_000, 300_000, 300_000, 300_000, 300_000, 310_000, 320_000))
    total = sum(ctx - 1002 for ctx in (100_000, 200_000, 260_000, 300_000, 100_000, 300_000, 80_000, 200_000, 300_000, 100_000,
                                       300_000, 310_000, 320_000, 20_000, 21_000))
    assert p["cache_read_tokens"] == {"total": total, "on_calls_above_threshold": above, "share_above": above / total}
    assert p["ceiling"]["kind"] == "ceiling_not_measurement"
    assert "ceiling" in p["note"] and "not a measurement" in p["note"]
    assert "2 session(s) reached 250,000 tokens" in p["finding"]
    assert {t["peak_context_tokens"] for t in p["top_sessions"]} == {300_000, 320_000}
    text = render_summary(summarise(scan_side([tmp_path], filters=Filters(), insights=InsightOptions()), top=0))
    assert "FINDING: 2 session(s)" in text and "Ceiling, not a measurement" in text


def test_context_threshold_is_a_setting(tmp_path):
    s = Session(sid(1))
    for i, ctx in enumerate((100_000, 150_000)):
        ctx_call(s, 10 * i, f"a{i}", ctx)
    s.write(tmp_path)
    low, _ = insights(tmp_path, context_threshold=120_000)
    high, _ = insights(tmp_path)
    assert low["context_pressure"]["sessions"]["reached_and_never_compacted_or_dropped"] == 1
    assert high["context_pressure"]["finding"] is None


# --------------------------------------------------------------------------------------------------
# Cache lifetime
# --------------------------------------------------------------------------------------------------

def test_long_cache_lifetime_premium_and_benefit_with_the_documented_weights(tmp_path):
    s = Session(sid(1), entry="cli")
    s.call(0, "m0", write=10_000, split=(0, 10_000))
    s.call(400, "m1", write=100, read=10_000, split=(0, 100))      # 400 s later: only the long lifetime still holds the prefix
    s.call(500, "m2", write=100, read=10_100, split=(100, 0))
    s.write(tmp_path)
    report, _ = insights(tmp_path)
    row = report["cache_lifetime"]["all"]
    assert row["written_at_long_lifetime"] == 10_100 and row["written_at_short_lifetime"] == 100
    assert row["reads_in_the_long_lifetime_window"] == 10_000
    assert row["premium_units"] == pytest.approx(0.75 * 10_100)
    assert row["benefit_units"] == pytest.approx(1.15 * 10_000)
    assert row["premium_exceeds_benefit"] is False
    assert row["written_and_not_read_again"] == 100 and row["of_which_by_the_last_call_of_a_thread"] == 100
    assert report["cache_lifetime"]["weights"] == {"input": 1.0, "output": 5.0, "write_5m": 1.25, "write_1h": 2.0, "read": 0.1}
    assert "not a provider fact" in report["cache_lifetime"]["weights_note"]
    assert "documented default, not a provider fact" in report["assumptions"]["cost_weights_line"]


def test_short_helper_sessions_that_never_read_after_the_short_lifetime_pay_for_nothing(tmp_path):
    for n in range(4):
        s = Session(sid(n + 1), entry="sdk-cli")
        s.call(0, f"h{n}0", write=30_000, split=(0, 30_000))
        s.call(20, f"h{n}1", write=50, read=30_000, split=(0, 50))
        s.write(tmp_path)
    report, _ = insights(tmp_path)
    klass = next(c for c in report["cache_lifetime"]["classes"] if c["class"].startswith("short sessions"))
    assert klass["runs"] == 4 and klass["reads_in_the_long_lifetime_window"] == 0
    assert klass["premium_units"] == pytest.approx(0.75 * 4 * 30_050) and klass["benefit_units"] == 0
    assert klass["premium_exceeds_benefit"] is True
    assert "Long pays?" in render_summary(summarise(scan_side([tmp_path], filters=Filters(), insights=InsightOptions()), top=0))


def test_price_weights_are_overridable_and_echoed(tmp_path):
    s = Session(sid(1))
    s.call(0, "m0", write=10_000, split=(0, 10_000))
    s.call(400, "m1", write=100, read=10_000, split=(0, 100))
    s.write(tmp_path)
    weights = CostWeights.parse("write_1h=1.25,write_5m=1.25")  # no premium for the long lifetime
    report, _ = insights(tmp_path, weights=weights)
    assert report["cache_lifetime"]["all"]["premium_units"] == 0
    assert report["assumptions"]["cost_weights"]["write_1h"] == 1.25
    assert "write 1h 1.25" in render_summary(summarise(scan_side([tmp_path], filters=Filters(), insights=InsightOptions(weights=weights)), top=0))
    for bad in ("write_1h", "colour=1", "read=-1", "read=x", "read=1,read=2"):
        with pytest.raises(InputError):
            CostWeights.parse(bad)


def test_cache_gaps_use_raw_clock_time_even_when_the_machine_was_quiet(tmp_path):
    s = Session(sid(1))
    s.call(0, "m0", write=10_000, split=(0, 10_000))
    s.call(2_000, "m1", read=10_000, write=10, split=(0, 10))  # 33 minutes with no record from anything: quiet time
    s.write(tmp_path)
    report, _ = insights(tmp_path)
    row = report["cache_lifetime"]["all"]
    assert report["quiet_time"]["quiet_spans"] == 1
    assert row["reads_in_the_long_lifetime_window"] == 10_000  # raw gap 2000 s is inside the long lifetime
    assert row["of_which_after_a_gap_containing_quiet_time"] == 10_000
    assert "clock time" in report["cache_lifetime"]["gap_basis"]


def test_mid_session_rewrites_name_the_visible_cause_and_idle_rewrites_are_separate(tmp_path):
    s = Session(sid(1))
    s.call(0, "m0", write=40_000, split=(40_000, 0))
    s.compact_boundary(5)
    s.call(10, "m1", write=15_000, read=20_000, split=(15_000, 0))
    s.call(20, "m2", write=12_000, read=20_000, split=(12_000, 0), model="model-b")   # a model switch
    s.attach(25, "queued_command")
    s.call(30, "m3", write=11_000, read=20_000, split=(11_000, 0), model="model-b")   # queued input arrived
    s.call(40, "m4", write=10_000, read=20_000, split=(10_000, 0), model="model-b")   # nothing recorded
    s.call(440, "m5", write=9_000, read=0, split=(9_000, 0), model="model-b")         # 400 s idle: past the short lifetime
    s.write(tmp_path)
    report, _ = insights(tmp_path)
    m = report["cache_lifetime"]["mid_session_rewrites"]
    assert m["events"] == 4 and m["tokens"] == 15_000 + 12_000 + 11_000 + 10_000
    causes = {c["cause"]: (c["events"], c["tokens"]) for c in m["by_cause"]}
    assert causes == {"compaction": (1, 15_000), "model switch": (1, 12_000), "queued input": (1, 11_000), "none recorded": (1, 10_000)}
    assert m["rewritten_after_idle_gap_tokens"] == 9_000
    writes = 40_000 + 15_000 + 12_000 + 11_000 + 10_000 + 9_000
    assert m["share_of_cache_writes"] == pytest.approx(48_000 / writes)


def test_a_write_with_no_recorded_lifetime_split_is_kept_apart_not_guessed(tmp_path):
    s = Session(sid(1))
    s.call(0, "m0", write=5_000)           # no cache_creation breakdown
    s.call(10, "m1", write=100, read=5_000)
    s.write(tmp_path)
    report, scan = insights(tmp_path)
    row = report["cache_lifetime"]["all"]
    assert row["written_without_split"] == 5_100 and row["written_at_long_lifetime"] == 0
    assert scan.rows[0].run.metrics["cache_write_long_tokens"] is None  # unknown, never zero


# --------------------------------------------------------------------------------------------------
# Session start
# --------------------------------------------------------------------------------------------------

def test_session_start_shares_and_always_loaded_block_sizes(tmp_path):
    a = Session(sid(1))
    a.shape(0.1, tool_count=3)
    a.snapshot(0.2)
    a.attach(0.3, "skill_listing", chars=3_600)
    a.attach(0.4, "agent_listing_delta", chars=1_800)
    a.attach(0.5, "instructions", chars=720)
    a.attach(0.6, "prompt_snapshot", chars=9_999)  # bookkeeping: never counted
    a.attach(0.7, "deferred_tools_record", chars=0)  # nothing rendered: no block
    a.call(1, "a0", write=30_000, split=(30_000, 0))
    a.attach(5, "skill_listing", chars=5_555)       # after the first call: not a start block
    a.call(10, "a1", write=1_000, read=30_000, split=(1_000, 0))
    a.write(tmp_path)
    b = Session(sid(2))
    b.attach(0.3, "skill_listing", chars=3_600)
    for i in range(5):
        b.call(1 + 10 * i, f"b{i}", write=28_000 if i == 0 else 100, read=0 if i == 0 else 28_000, split=(28_000 if i == 0 else 100, 0))
    b.write(tmp_path)
    report, _ = insights(tmp_path)
    s = report["session_start"]
    writes = 30_000 + 1_000 + 28_000 + 400
    assert s["cache_write_tokens_all"] == writes
    assert s["first_call_cache_write"]["tokens_on_first_calls"] == 58_000
    assert s["first_call_cache_write"]["share_of_all_cache_writes"] == pytest.approx(58_000 / writes)
    assert s["first_call_cache_write"]["main_threads"]["median"] == 29_000
    assert s["short_sessions"]["max_model_calls"] == 3 and s["short_sessions"]["threads"] == 1
    assert s["short_sessions"]["share_of_all_cache_writes_threads"] == pytest.approx(31_000 / writes)
    blocks = {x["block"]: x for x in s["always_loaded_blocks"]}
    assert blocks["skill listing"]["sessions"] == 2 and blocks["skill listing"]["chars_median"] == 3_600
    assert blocks["skill listing"]["estimated_tokens_median"] == pytest.approx(3_600 / 3.6)
    assert blocks["agent listing"]["chars_median"] == 1_800 and blocks["instruction and memory files"]["chars_median"] == 720
    assert "tool schemas (request shape)" in blocks and "system prompt (request shape)" in blocks
    assert blocks["tool schemas (request shape)"]["sessions"] == 1
    assert 9_999 not in {x["chars_median"] for x in blocks.values()} and "other start context" not in blocks
    assert "characters / 3.6" in s["block_rule"] and "Bookkeeping" in s["block_rule"]
    other, _ = insights(tmp_path, chars_per_token=4.0)
    assert next(x for x in other["session_start"]["always_loaded_blocks"] if x["block"] == "skill listing")["estimated_tokens_median"] == pytest.approx(900)


# --------------------------------------------------------------------------------------------------
# Sub-agents
# --------------------------------------------------------------------------------------------------

def test_sub_agent_runs_parent_comparison_and_dispatch_errors(tmp_path):
    main_session = Session(sid(1))
    main_session.call(1, "p0", write=1_000, tools=[tool("d1", "Agent", prompt=COMMAND_MARKER), tool("d2", "Agent"), tool("d3", "Agent")])
    main_session.result(2, "d1", 40, error=True)
    main_session.result(3, "d2", 30, tool_use_result={"isAsync": True, "status": "async_launched", "agentId": "agent-b"})
    main_session.result(4, "d3", 30)
    main_session.write(tmp_path)
    root = tmp_path / sid(1) / "subagents"
    a = Session(sid(1), sidechain=True, agent="agent-a")
    a.call(10, "sa0", write=5_000, tools=[tool("x1", "Bash", command="make")])
    a.result(11, "x1", 20, error=True)
    a.call(12, "sa1", write=10, read=5_000, text="t" * 150)
    a.write(root, name="agent-a.jsonl")
    b = Session(sid(1), sidechain=True, agent="agent-b")
    b.call(20, "sb0", write=800, text="u" * 900, stop="end_turn")
    b.write(root, name="agent-b.jsonl")
    c = Session(sid(1), sidechain=True, agent="agent-c")
    c.call(30, "sc0", write=600, text="no", stop="refusal")
    c.write(root, name="agent-c.jsonl")

    report, _ = insights(tmp_path)
    s = report["sub_agents"]
    assert s["runs"] == 3
    assert s["starting_context_tokens"]["median"] == 802 and s["starting_context_tokens"]["n"] == 3
    assert s["input_side_tokens_total"] == (5_002 + 5_012) + 802 + 602
    assert s["final_answer_chars"]["median"] == 150 and s["final_answer_chars"]["under_200"] == 2 and s["final_answer_chars"]["max"] == 900
    assert s["ended_on_tool_error"] == 1 and s["ended_on_refusal"] == 1
    assert s["parent_sessions_with_sub_agents"] == 1 and s["parents_outspent_by_sub_agents"] == 1
    assert s["sub_agent_weighted_cost"] > s["parent_weighted_cost"] > 0
    assert s["dispatch"] == {"calls": 3, "errors": 1, "error_rate": pytest.approx(1 / 3), "asynchronous": 1}
    top = s["most_expensive_runs"]
    assert top[0]["final_answer_chars"] == 150 and top[0]["ended_on"] == "tool error"   # the costliest run (agent-a): its last tool result was an error
    assert {r["ended_on"] for r in top} == {"tool error", "text or other", "refusal"} and len(top) == 3
    assert all(r["session"] == sid(1)[:8] for r in top)
    assert "later" in s["async_note"] and "dispatch result is not the length of the answer" in s["async_note"]


# --------------------------------------------------------------------------------------------------
# Tool results
# --------------------------------------------------------------------------------------------------

def test_tool_result_sizes_by_tool_and_harness_truncation(tmp_path):
    s = Session(sid(1))
    s.call(1, "m0", write=100, tools=[tool("t1", "Bash"), tool("t2", "Bash"), tool("t3", "Read"), tool("t4", "Bash")])
    s.result(2, "t1", 100)
    s.result(3, "t2", 20_000, error=True)
    s.result(4, "t3", 5_000)
    s.result(5, "t4", 300, prefix="<persisted-output>")
    s.write(tmp_path)
    report, _ = insights(tmp_path)
    t = report["tool_results"]
    bash = next(x for x in t["by_tool"] if x["tool"] == "Bash")
    assert bash["results"] == 3 and bash["total_chars"] == 100 + 20_000 + 300 and bash["max"] == 20_000
    assert bash["errors"] == 1 and bash["truncated_by_harness"] == 1
    assert next(x for x in t["by_tool"] if x["tool"] == "Read")["total_chars"] == 5_000
    assert sum(b["results"] for b in t["size_bands"]) == 4
    bands = {b["band"]: b["results"] for b in t["size_bands"]}
    assert bands["under 1k"] == 2 and bands["1k to 10k"] == 1 and bands["10k to 30k"] == 1
    assert t["truncated_by_harness"] == 1


def test_tool_result_share_of_cache_reads_is_estimated_and_compaction_clears_it(tmp_path):
    s = Session(sid(1))
    s.call(1, "m0", write=100, tools=[tool("t1", "Read")])
    s.result(2, "t1", 36_000)
    s.call(10, "m1", write=100, read=50_000)
    s.call(20, "m2", write=100, read=50_000)
    s.write(tmp_path)
    report, _ = insights(tmp_path)
    t = report["tool_results"]
    assert t["estimated_cache_read_tokens_that_are_tool_results"] == pytest.approx(10_000)   # 36000 chars / 3.6, read by m2 only
    assert t["estimated_share_of_cache_read_tokens"] == pytest.approx(0.10)
    assert "estimate" in t["estimate_rule"] and "3.6" in t["estimate_rule"]
    s2 = Session(sid(2))
    s2.call(1, "n0", write=100, tools=[tool("u1", "Read")])
    s2.result(2, "u1", 36_000)
    s2.compact_boundary(5)
    s2.call(10, "n1", write=100, read=50_000)
    s2.call(20, "n2", write=100, read=50_000)
    only = tmp_path / "second"
    s2.write(only)
    other, _ = insights(only)
    assert other["tool_results"]["estimated_cache_read_tokens_that_are_tool_results"] == 0


# --------------------------------------------------------------------------------------------------
# Waiting inside turns and quiet time
# --------------------------------------------------------------------------------------------------

def test_waits_are_split_by_category_and_leave_out_background_and_dispatch(tmp_path):
    s = Session(sid(1))
    s.call(1, "m0", tools=[tool("w1", "Bash", command=f"sleep 400 # {COMMAND_MARKER}")])
    s.result(401, "w1", 10)
    s.call(402, "m1", tools=[tool("w2", "PowerShell", command=f"make all {COMMAND_MARKER}")])
    s.result(752, "w2", 10)
    s.call(753, "m2", tools=[tool("w3", "Bash", command="sleep 900", run_in_background=True)])
    s.result(1653, "w3", 10)
    s.call(1654, "m3", tools=[tool("w4", "Read", file_path=COMMAND_MARKER)])
    s.result(1754, "w4", 10)
    s.call(1755, "m4", tools=[tool("w5", "AskUserQuestion")])
    s.result(2099, "w5", 10)
    s.write(tmp_path)
    report, scan = insights(tmp_path)
    w = report["tool_waits"]
    assert w["calls_at_least_threshold_raw"] == 3 and w["calls_at_least_threshold_after_quiet_removed"] == 3
    assert w["hours_raw"] == pytest.approx((400 + 350 + 344) / 3600)
    categories = {c["category"]: c["calls"] for c in w["by_category"]}
    assert categories == {"sleep or poll loop": 1, "other shell command": 1, "other tool": 1}
    assert w["excluded"]["background_shell_calls"] == 1
    assert scan.rows[0].run.metrics["tool_wait_ms"] == (400 + 350 + 344) * 1000
    assert COMMAND_MARKER not in json.dumps(report)


def test_wait_threshold_is_a_setting(tmp_path):
    s = Session(sid(1))
    s.call(1, "m0", tools=[tool("w1", "Bash", command="make")])
    s.result(101, "w1", 10)
    s.write(tmp_path)
    assert insights(tmp_path)[0]["tool_waits"]["calls_at_least_threshold_after_quiet_removed"] == 0
    assert insights(tmp_path, wait_threshold_s=60)[0]["tool_waits"]["calls_at_least_threshold_after_quiet_removed"] == 1


def test_quiet_time_is_removed_from_waits_and_wall_time_and_both_are_reported(tmp_path):
    ten_hours = 36_000
    s = Session(sid(1))
    s.call(100, "m0", tools=[tool("w1", "Bash", command="sleep 5")])
    s.result(100 + ten_hours, "w1", 10)       # the laptop slept in the middle of this tool call
    s.write(tmp_path)
    other = Session(sid(2))                   # a second session records at the start and again at the end: the only activity
    other.call(0, "o0", write=10)
    other.call(120, "o1", write=10, read=10)
    other.call(200 + ten_hours, "o2", write=10, read=10)
    other.write(tmp_path)
    report, scan = insights(tmp_path)
    q, w = report["quiet_time"], report["tool_waits"]
    assert q["quiet_spans"] == 1 and q["quiet_hours"] > 9.9 and q["quiet_share"] > 0.95
    assert w["hours_raw"] == pytest.approx(10.0) and w["calls_at_least_threshold_raw"] == 1
    assert w["calls_at_least_threshold_after_quiet_removed"] == 0 and w["calls_that_contained_quiet_time"] == 1
    assert w["quiet_hours_removed"] > 9.9
    row = next(r for r in scan.rows if r.session == sid(1)[:8])
    assert row.run.metrics["tool_wait_ms"] == 0 and row.run.metrics["active_wall_time_ms"] < 60_000
    assert row.wall_ms == pytest.approx(ten_hours * 1000)
    text = render_summary(summarise(scan, top=3))
    assert "active)" in text
    off, scan_off = insights(tmp_path, quiet_gap_minutes=0)
    assert off["quiet_time"]["enabled"] is False and off["tool_waits"]["calls_at_least_threshold_after_quiet_removed"] == 1
    assert next(r for r in scan_off.rows if r.session == sid(1)[:8]).run.metrics["active_wall_time_ms"] == ten_hours * 1000


def test_quiet_time_rule_unit():
    quiet = QuietTime(20)
    for second in (0, 5, 30, 60, 3_600, 3_605):
        quiet.add(1_800_000_000 * 1_000_000_000 + second * 1_000_000_000)
    quiet.finish()
    origin = 1_800_000_000 * 1_000_000_000
    assert len(quiet.start_ns) == 1
    assert quiet.overlap_s(origin, origin + 3_700 * 1_000_000_000) == pytest.approx(3_600 - 70, abs=20)
    assert quiet.overlap_s(origin, origin + 50 * 1_000_000_000) == 0
    assert QuietTime(0).finish().overlap_s(origin, origin + 10**13) == 0


# --------------------------------------------------------------------------------------------------
# Output, privacy and the compare budgets
# --------------------------------------------------------------------------------------------------

def _mixed_folder(root):
    s = Session(sid(1))
    s.prompt(0)
    s.attach(0.5, "skill_listing", chars=900)
    s.call(1, "m0", write=900, tools=[tool("t1", "Bash", command=f"sleep 400 {COMMAND_MARKER}", description=COMMAND_MARKER)], text=COMMAND_MARKER)
    s.result(401, "t1", 200)
    s.call(402, "m1", write=10, read=900, tools=[tool("t2", "Read", file_path=COMMAND_MARKER)])
    s.result(403, "t2", 100)
    s.write(root)


def test_no_prompt_argument_command_or_result_text_appears_in_any_output(tmp_path, capsys):
    _mixed_folder(tmp_path)
    out = tmp_path / "report.json"
    assert main(["summary", str(tmp_path), "--json", str(out)]) == 0
    captured = capsys.readouterr()
    for marker in ALL_MARKERS:
        assert marker not in captured.out and marker not in captured.err and marker not in out.read_text(encoding="utf-8")
    report = json.loads(out.read_text(encoding="utf-8"))
    assert {"quiet_time", "context_pressure", "cache_lifetime", "session_start", "sub_agents", "tool_results", "tool_waits"} <= set(report["insights"])
    assert "SESSION INSIGHTS" in captured.out and "documented default, not a provider fact" in captured.out
    json.dumps(report, allow_nan=False)


def test_no_insights_flag_leaves_the_summary_as_it_was(tmp_path, capsys):
    _mixed_folder(tmp_path)
    out = tmp_path / "report.json"
    assert main(["summary", str(tmp_path), "--no-insights", "--json", str(out)]) == 0
    assert "SESSION INSIGHTS" not in capsys.readouterr().out
    assert "insights" not in json.loads(out.read_text(encoding="utf-8"))


def test_insight_flags_reach_the_report_and_bad_values_are_refused(tmp_path, capsys):
    _mixed_folder(tmp_path)
    out = tmp_path / "report.json"
    assert main(["summary", str(tmp_path), "--context-threshold", "1000", "--wait-threshold", "100", "--quiet-gap", "5",
                 "--cache-lifetimes", "60,600", "--short-session-calls", "1", "--chars-per-token", "4",
                 "--cost-weights", "write_1h=3", "--json", str(out)]) == 0
    a = json.loads(out.read_text(encoding="utf-8"))["insights"]["assumptions"]
    assert (a["context_threshold_tokens"], a["wait_threshold_seconds"], a["quiet_gap_minutes"]) == (1000, 100.0, 5.0)
    assert (a["cache_lifetime_short_seconds"], a["cache_lifetime_long_seconds"], a["short_session_calls"], a["chars_per_token"]) == (60.0, 600.0, 1, 4.0)
    assert a["cost_weights"]["write_1h"] == 3.0
    capsys.readouterr()
    for bad in (["--cache-lifetimes", "600,60"], ["--cache-lifetimes", "x"], ["--context-threshold", "0"], ["--cost-weights", "read=-2"]):
        assert main(["summary", str(tmp_path), *bad]) == 64


def _cohort(root, side, peak, count=3):
    for i in range(count):
        s = Session(sid(100 * side + i))
        s.call(0, f"{side}-{i}-a", write=1_000, read=peak - 1_002)
        s.call(5, f"{side}-{i}-b", write=10, read=peak - 12)
        s.write(root / f"side{side}")


def test_compare_budgets_a_session_insight_measurement_and_the_result_stays_valid(tmp_path):
    _cohort(tmp_path, 1, 100_000)
    _cohort(tmp_path, 2, 150_000)
    policy = tmp_path / "policy.yaml"
    policy.write_bytes(b'schema_version: "1.0"\nlimits:\n  peak_context_tokens:\n    max_increase_pct: 10\n'
                       b'  tool_wait_ms:\n    max: 1000\n')
    out = tmp_path / "out"
    code = main(["compare", "--baseline", str(tmp_path / "side1"), "--candidate", str(tmp_path / "side2"), "--policy", str(policy), "--out", str(out)])
    result = json.loads((out / "result.json").read_text(encoding="utf-8"))
    assert code == 1 and result["verdict"] == "OVER_BUDGET"
    blocked = [f for f in result["findings"] if f["code"] == "BUDGET_EXCEEDED"]
    assert [f["metric"] for f in blocked] == ["peak_context_tokens"]
    assert blocked[0]["baseline"] == 100_000 and blocked[0]["candidate"] == 150_000
    metrics = result["tasks"][0]["metrics"]
    assert metrics["tool_wait_ms"]["candidate"]["median"] == 0 and metrics["active_wall_time_ms"]["baseline"]["n"] == 3
    VALIDATOR.validate(result)
    html = (out / "report.html").read_text(encoding="utf-8")
    assert "Peak context of the main thread" in html


def test_compare_without_a_session_insight_budget_does_not_run_the_second_pass(tmp_path):
    _cohort(tmp_path, 1, 100_000)
    scan = scan_side([tmp_path / "side1"], filters=Filters())
    assert scan.quiet is None and all(r.facts is None for r in scan.rows)
    assert scan.rows[0].run.metrics["peak_context_tokens"] is None
    out = tmp_path / "out"
    _cohort(tmp_path, 2, 100_000)
    assert main(["compare", "--baseline", str(tmp_path / "side1"), "--candidate", str(tmp_path / "side2"), "--out", str(out)]) in (0, 1, 2)
    result = json.loads((out / "result.json").read_text(encoding="utf-8"))
    assert "peak_context_tokens" not in result["tasks"][0]["metrics"]


def test_a_filtered_scan_says_quiet_time_may_be_overstated(tmp_path):
    _mixed_folder(tmp_path)
    scan = scan_side([tmp_path], filters=Filters(projects=(tmp_path.name,)), insights=InsightOptions())
    assert "caution" in summarise(scan)["insights"]["quiet_time"]
    scan = scan_side([tmp_path], filters=Filters(max_calls=5), insights=InsightOptions())  # still read for its record times
    assert "caution" not in summarise(scan)["insights"]["quiet_time"]


INSIGHTS_SCHEMA = json.loads((Path(__file__).resolve().parents[1] / "docs" / "insights.schema.json").read_text(encoding="utf-8"))


def test_the_insights_json_satisfies_its_schema_for_a_full_and_an_empty_selection(tmp_path, capsys):
    _mixed_folder(tmp_path)
    sub = Session(sid(9), sidechain=True, agent="agent-a")
    sub.call(30, "z0", write=100, text="ok")
    sub.write(tmp_path / sid(1) / "subagents", name="agent-a.jsonl")
    out = tmp_path / "report.json"
    assert main(["summary", str(tmp_path), "--json", str(out)]) == 0
    Draft202012Validator(INSIGHTS_SCHEMA, format_checker=FormatChecker()).validate(json.loads(out.read_text(encoding="utf-8"))["insights"])
    Draft202012Validator.check_schema(INSIGHTS_SCHEMA)
    # a folder with no sub-agents, no waits and no compaction: every share is None, never NaN
    lone = tmp_path / "lone"
    s = Session(sid(5))
    s.call(0, "m0", write=10)
    s.write(lone)
    report, _ = insights(lone)
    Draft202012Validator(INSIGHTS_SCHEMA).validate(json.loads(json.dumps(report, allow_nan=False)))


def test_hash_labels_hides_tool_names_in_the_new_tables_too(tmp_path, capsys):
    s = Session(sid(1))
    s.call(1, "m0", tools=[tool("t1", "mcp__synthserver__lookup", query="q"), tool("t2", "Bash", command="sleep 600")])
    s.result(2, "t1", 50)
    s.result(700, "t2", 50)
    s.call(701, "m1", tools=[tool("t3", "mcp__synthserver__slow")])
    s.result(1_100, "t3", 50)
    s.write(tmp_path)
    out = tmp_path / "report.json"
    assert main(["summary", str(tmp_path), "--hash-labels", "--json", str(out)]) == 0
    text = capsys.readouterr().out
    body = out.read_text(encoding="utf-8")
    for name in ("synthserver", "mcp__", tmp_path.name):
        assert name not in text and name not in body
    assert "tool-" in body
    assert main(["summary", str(tmp_path), "--json", str(out)]) == 0   # without the flag the names are shown, as for project names
    assert "mcp__synthserver__lookup" in capsys.readouterr().out


def test_top_limits_the_listed_sessions_and_never_lists_more_than_five(tmp_path):
    for n in range(7):
        s = Session(sid(n + 1))
        ctx_call(s, 0, f"a{n}", 100_000)
        s.write(tmp_path)
    for top, expected in ((10, 5), (2, 2), (0, 0)):
        scan = scan_side([tmp_path], filters=Filters(), insights=InsightOptions(context_threshold=50_000, top=min(top, 5)))
        report = summarise(scan, top=top)["insights"]
        assert len(report["context_pressure"]["top_sessions"]) == expected
        assert report["context_pressure"]["sessions"]["reached_and_never_compacted_or_dropped"] == 7


def test_rank_by_wall_time_uses_active_time_when_quiet_time_is_known(tmp_path):
    long_idle = Session(sid(1))                    # 10 h first to last record, nearly all of it quiet
    long_idle.call(0, "a0", write=10)
    long_idle.call(36_000, "a1", write=10, read=10)
    long_idle.write(tmp_path)
    busy = Session(sid(2))                         # 1 h of continuous work, after the idle session ended
    for i in range(61):
        busy.call(40_000 + i * 60, f"b{i}", write=10)
    busy.write(tmp_path)
    scan = scan_side([tmp_path], filters=Filters(), insights=InsightOptions())
    report = summarise(scan, top=2, rank_by="wall-time")
    assert [t["session"] for t in report["top_runs"]] == [sid(2)[:8], sid(1)[:8]]
    assert report["top_runs"][1]["wall_hours"] == pytest.approx(10.0) and report["top_runs"][1]["active_hours"] < 0.5
