# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""The built-in readers for Claude Code transcripts, Claude Code telemetry and Codex rollouts."""
import json

import pytest

from agent_release_witness.traces import (TraceFormatError, detect_format, iter_trace_files, read_run_file,
                                          read_runs, to_otlp)
from agent_release_witness.traces.model import iso_to_ns
from trace_fixtures import (SESSION, assistant, codex_records, otel_lines, session_records, stamp,
                            usage, user_prompt, write_jsonl, write_session)


# ---------------------------------------------------------------- Claude Code session transcript

def test_session_counts_usage_once_per_message_id(tmp_path):
    (run,) = read_run_file(write_session(tmp_path))
    ids = [c.call_id for c in run.model_calls]
    assert ids.count("msg_1") == 1
    first = next(c for c in run.model_calls if c.call_id == "msg_1")
    assert (first.input_tokens, first.cache_creation_tokens, first.cache_read_tokens,
            first.output_tokens, first.reasoning_tokens) == (2, 100, 1000, 50, 10)
    assert first.provenance.lines == (3, 4)
    assert any("usage counted once" in note for note in first.notes)


def test_session_keeps_cache_separate_and_names_the_accounting(tmp_path):
    (run,) = read_run_file(write_session(tmp_path))
    call = next(c for c in run.model_calls if c.call_id == "msg_1")
    assert call.accounting == "input_excludes_cache"
    assert call.total_input_tokens == 2 + 100 + 1000
    totals = run.totals()
    assert totals["cache_read_tokens"]["total"] == 1000 + 1200 + 1300 + 1400 + 500
    assert totals["input_tokens"]["total"] == 2 + 3 + 3 + 3 + 7 + 4000


def test_session_tools_have_names_errors_and_timestamps(tmp_path):
    (run,) = read_run_file(write_session(tmp_path))
    tools = {t.tool_id: t for t in run.tool_calls}
    assert sorted(tools) == ["tool_1", "tool_2", "tool_3", "tool_sub1"]
    assert tools["tool_2"].is_error is True and tools["tool_1"].is_error is False
    assert tools["tool_1"].name == "Bash"
    assert tools["tool_1"].end_ns - tools["tool_1"].start_ns == 1_500_000_000
    # a repeat of the same tool right after its own failure is attempt 2
    assert [tools[k].attempt for k in ("tool_1", "tool_2", "tool_3")] == [1, 1, 2]
    assert tools["tool_2"].provenance.lines == (6, 7)


def test_missing_error_flag_is_unknown_not_success(tmp_path):
    (run,) = read_run_file(write_session(tmp_path))
    sub = next(t for t in run.tool_calls if t.tool_id == "tool_sub1")
    assert sub.is_error is None and sub.attempt is None
    assert any("tool outcome" in m for m in run.missing_measurements())


def test_sub_agent_files_are_part_of_the_session(tmp_path):
    (run,) = read_run_file(write_session(tmp_path))
    assert run.sub_agent_files == 1
    sub = next(c for c in run.model_calls if c.call_id == "msg_sub1")
    assert sub.sidechain and sub.agent_id == "agentA1" and sub.provenance.file == "subagents/agent-A1.jsonl"
    assert len(run.source_sha256) == 2
    (alone,) = read_run_file(write_session(tmp_path / "x", subagents=False))
    assert alone.sub_agent_files == 0 and len(alone.model_calls) == len(run.model_calls) - 1
    (without,) = read_run_file(write_session(tmp_path / "y"), format="claude-code", include_subagents=False)
    assert without.sub_agent_files == 0


def test_sidechain_records_in_the_session_file_are_flagged(tmp_path):
    records = session_records()
    records.insert(3, assistant("sc", "u1", "msg_side", 2.2, [{"type": "text", "text": "t"}],
                                usage(1, 0, 0, 1), sidechain=True))
    path = tmp_path / "s.jsonl"
    write_jsonl(path, records)
    (run,) = read_run_file(path)
    assert next(c for c in run.model_calls if c.call_id == "msg_side").sidechain is True
    assert any("sidechain records" in n for n in run.notes)


def test_advisor_tokens_are_a_separate_call_not_folded_in(tmp_path):
    (run,) = read_run_file(write_session(tmp_path))
    advisor = [c for c in run.model_calls if c.kind == "advisor"]
    assert len(advisor) == 1 and advisor[0].model == "synthetic-advisor" and advisor[0].input_tokens == 4000
    parent = next(c for c in run.model_calls if c.call_id == "msg_4")
    assert parent.input_tokens == 3 and parent.cache_creation_tokens == 50


def test_api_error_messages_are_excluded_and_counted(tmp_path):
    (run,) = read_run_file(write_session(tmp_path))
    assert all(c.model != "<synthetic>" for c in run.model_calls)
    assert run.excluded == {"api_error_or_synthetic_messages": 1}


def test_absent_counters_are_missing_never_zero(tmp_path):
    records = session_records()
    for r in records:
        if r["type"] == "assistant" and r["message"]["id"] == "msg_2":
            del r["message"]["usage"]["cache_read_input_tokens"]
        if r["type"] == "assistant" and r["message"]["id"] == "msg_3":
            del r["message"]["usage"]
    path = tmp_path / "s.jsonl"
    write_jsonl(path, records)
    (run,) = read_run_file(path)
    by_id = {c.call_id: c for c in run.model_calls}
    assert by_id["msg_2"].cache_read_tokens is None and by_id["msg_2"].total_input_tokens is None
    assert by_id["msg_3"].input_tokens is None and by_id["msg_3"].output_tokens is None
    assert any(m.startswith("output_tokens (1 of") for m in run.missing_measurements())
    assert run.totals()["cache_read_tokens"]["calls_missing"] == 2


def test_lines_with_different_usage_use_the_one_with_most_output(tmp_path):
    records = session_records()
    for r in records:
        if r["type"] == "assistant" and r["uuid"] == "a1":
            r["message"]["usage"] = usage(2, 100, 1000, 4)
    path = tmp_path / "s.jsonl"
    write_jsonl(path, records)
    (run,) = read_run_file(path)
    call = next(c for c in run.model_calls if c.call_id == "msg_1")
    assert call.output_tokens == 50 and any("differed" in n for n in call.notes)


def test_wall_time_and_timing(tmp_path):
    (run,) = read_run_file(write_session(tmp_path))
    assert run.wall_time_ms == (iso_to_ns(stamp(11)) - iso_to_ns(stamp(1))) / 1e6
    call = next(c for c in run.model_calls if c.call_id == "msg_1")
    assert call.timing_basis == "parent record to last streamed block"
    assert call.end_ns - call.start_ns == 1_500_000_000


def test_damaged_last_line_is_counted_not_fatal(tmp_path):
    path = tmp_path / "s.jsonl"
    write_jsonl(path, session_records(), trailer='{"type": "assistant", "mess')
    (run,) = read_run_file(path)
    assert any("unreadable line" in n for n in run.notes)


def test_session_without_user_or_assistant_records_is_an_error(tmp_path):
    path = tmp_path / "s.jsonl"
    write_jsonl(path, [{"type": "queue-operation", "operation": "enqueue", "timestamp": stamp(0),
                        "sessionId": SESSION, "version": "2.1.295"}])
    with pytest.raises(TraceFormatError) as err:
        read_run_file(path)
    assert "claude-code-session" in str(err.value) and "2.1.295" in str(err.value)


# ---------------------------------------------------------------- Claude Code OpenTelemetry export

def write_otel(path):
    path.write_text("\n".join(otel_lines()) + "\n", encoding="utf-8")
    return path


def test_otel_reads_runs_with_the_same_rules_as_the_hand_conversion(tmp_path):
    runs = read_run_file(write_otel(tmp_path / "t.jsonl"))
    assert len(runs) == 1  # the side request has no interaction root and the replayed batch is one span set
    (run,) = runs
    assert run.format == "claude-code-otel" and run.format_version == "2.1.295"
    assert len(run.model_calls) == 2 and len(run.tool_calls) == 2
    first = run.model_calls[0]
    assert (first.input_tokens, first.cache_read_tokens, first.cache_creation_tokens, first.output_tokens) == \
        (5, 900, 80, 40)
    assert first.total_input_tokens == 985 and first.attempt == 1 and first.success is True
    assert run.model_calls[1].attempt == 2
    assert [t.is_error for t in run.tool_calls] == [True, False]
    assert [t.attempt for t in run.tool_calls] == [1, 2]
    assert run.wall_time_ms == 20_000.0
    assert any("side requests" in n for n in run.notes)


def test_otel_pretty_printed_single_document(tmp_path):
    batch = json.loads(otel_lines()[0])
    path = tmp_path / "t.json"
    path.write_text(json.dumps(batch, indent=1), encoding="utf-8")
    assert len(read_run_file(path)[0].model_calls) == 2


def test_otel_never_carries_account_fields(tmp_path):
    (run,) = read_run_file(write_otel(tmp_path / "t.jsonl"))
    assert "synthetic-account" not in json.dumps(to_otlp(run))


# ---------------------------------------------------------------- Codex rollout

def write_codex(path, version="0.167.0-alpha.3.2"):
    write_jsonl(path, codex_records(version))
    return path


def test_codex_rollout_reads_usage_with_input_including_cache(tmp_path):
    (run,) = read_run_file(write_codex(tmp_path / "rollout-synthetic.jsonl"))
    assert run.format == "codex-rollout" and run.format_version == "0.167.0-alpha.3.2"
    assert run.provider == "openai" and run.session_id == "codex-synthetic-1"
    a, b = run.model_calls
    assert (a.input_tokens, a.cache_read_tokens, a.output_tokens, a.reasoning_tokens) == (1000, 0, 100, 40)
    assert b.accounting == "input_includes_cache" and b.total_input_tokens == 1500
    assert b.cache_read_tokens == 1000 and a.model == "synthetic-model-c"
    assert [t.name for t in run.tool_calls] == ["exec", "read_file"]
    assert run.tool_calls[0].end_ns - run.tool_calls[0].start_ns == 3_000_000_000


def test_codex_never_reports_a_tool_outcome_it_does_not_have(tmp_path):
    (run,) = read_run_file(write_codex(tmp_path / "r.jsonl"))
    assert all(t.is_error is None and t.attempt is None for t in run.tool_calls)
    assert any(m.startswith("tool outcome") for m in run.missing_measurements())


def test_codex_unverified_version_is_flagged(tmp_path):
    (run,) = read_run_file(write_codex(tmp_path / "r.jsonl", version="9.9.9"))
    assert any("outside the versions" in n for n in run.notes)


def test_codex_rollout_without_usage_is_an_error(tmp_path):
    path = tmp_path / "r.jsonl"
    write_jsonl(path, codex_records()[:2])
    with pytest.raises(TraceFormatError) as err:
        read_run_file(path)
    assert "codex-rollout" in str(err.value) and "0.167" in str(err.value)


def test_codex_cache_larger_than_input_is_unknown_not_trusted(tmp_path):
    records = codex_records()
    for r in records:
        if r["type"] == "token_usage_record":
            r["payload"]["usage"]["cached_input_tokens"] = 999_999
    path = tmp_path / "r.jsonl"
    write_jsonl(path, records)
    (run,) = read_run_file(path)
    assert all(c.cache_read_tokens is None for c in run.model_calls)


# ---------------------------------------------------------------- detection and errors

def test_detection_names_format_and_version(tmp_path):
    assert detect_format(write_session(tmp_path / "a")).describe() == \
        "detected: claude-code-session; version field seen: 2.1.295"
    assert detect_format(write_otel(tmp_path / "t.jsonl")).format == "claude-code-otel"
    assert detect_format(write_codex(tmp_path / "r.jsonl")).format == "codex-rollout"
    plain = tmp_path / "p.json"
    plain.write_text(json.dumps({"resourceSpans": []}), encoding="utf-8")
    assert detect_format(plain).format == "otlp"
    other = tmp_path / "o.jsonl"
    other.write_text('{"hello": 1}\n', encoding="utf-8")
    assert detect_format(other).describe() == "detected: unknown; version field seen: none"


def test_unrecognised_file_gets_a_clear_error_that_does_not_echo_contents(tmp_path):
    other = tmp_path / "o.jsonl"
    other.write_text('{"secret-looking-key": "do not echo this"}\n', encoding="utf-8")
    with pytest.raises(TraceFormatError) as err:
        read_run_file(other)
    text = str(err.value)
    assert "detected: unknown" in text and "version field seen: none" in text
    assert "do not echo this" not in text and "secret-looking-key" not in text


def test_forcing_the_wrong_format_names_what_was_found(tmp_path):
    with pytest.raises(TraceFormatError) as err:
        read_run_file(write_codex(tmp_path / "r.jsonl"), format="claude-code")
    assert "detected: codex-rollout; version field seen: 0.167.0-alpha.3.2" in str(err.value)


def test_unknown_format_name_is_rejected(tmp_path):
    with pytest.raises(TraceFormatError):
        read_run_file(write_codex(tmp_path / "r.jsonl"), format="nonsense")


def test_generic_otlp_is_not_read_by_this_package(tmp_path):
    plain = tmp_path / "p.json"
    plain.write_text(json.dumps({"resourceSpans": []}), encoding="utf-8")
    with pytest.raises(TraceFormatError) as err:
        read_run_file(plain)
    assert "detected: otlp" in str(err.value)


# ---------------------------------------------------------------- folders

def test_folder_walk_skips_session_companions(tmp_path):
    write_session(tmp_path, "s1")
    write_session(tmp_path, "s2")
    files = [p.name for p in iter_trace_files([tmp_path])]
    assert files == ["s1.jsonl", "s2.jsonl"]
    runs = read_runs(tmp_path)
    assert len(runs) == 2 and all(r.sub_agent_files == 1 for r in runs)


def test_a_folder_without_traces_is_an_error(tmp_path):
    with pytest.raises(TraceFormatError):
        read_runs(tmp_path)


# ---------------------------------------------------------------- OTLP export

def test_to_otlp_writes_total_input_with_cache_subsets_and_omits_unknowns(tmp_path):
    (run,) = read_run_file(write_session(tmp_path))
    doc = to_otlp(run, "task-x")
    spans = doc["resourceSpans"][0]["scopeSpans"][0]["spans"]
    assert doc["resourceSpans"][0]["resource"]["attributes"][-1]["value"]["stringValue"] == "task-x"
    by_name = {}
    for s in spans:
        by_name.setdefault(s["name"], []).append({a["key"]: a["value"] for a in s["attributes"]})
    first = next(a for a in by_name["chat synthetic-model-a"]
                 if a["agent_release_witness.source"]["stringValue"].endswith(":3,4"))
    assert first["gen_ai.usage.input_tokens"] == {"intValue": "1102"}
    assert first["gen_ai.usage.cache_read.input_tokens"] == {"intValue": "1000"}
    assert first["gen_ai.usage.cache_write.input_tokens"] == {"intValue": "100"}
    assert "agentcostwitness.attempt" not in first  # model-call retries are not in a transcript
    sub_tool = by_name["execute_tool Read"][0]
    assert "agentcostwitness.attempt" not in sub_tool  # outcome unknown, so no attempt number


def test_to_otlp_leaves_out_total_input_when_a_part_is_unknown(tmp_path):
    records = session_records()
    for r in records:
        if r["type"] == "assistant" and r["message"]["id"] == "msg_2":
            del r["message"]["usage"]["cache_read_input_tokens"]
    path = tmp_path / "s.jsonl"
    write_jsonl(path, records)
    (run,) = read_run_file(path)
    spans = to_otlp(run)["resourceSpans"][0]["scopeSpans"][0]["spans"]
    span = next(s for s in spans if s["attributes"] and any(
        a["key"] == "agent_release_witness.source" and a["value"]["stringValue"].endswith(":6")
        for a in s["attributes"]) and s["name"].startswith("chat"))
    keys = {a["key"] for a in span["attributes"]}
    assert "gen_ai.usage.input_tokens" not in keys and "gen_ai.usage.cache_write.input_tokens" in keys


def test_demo_prompt_helpers_are_unused_text_only():
    # The synthetic prompt text must never reach a record.
    assert "synthetic task text" not in json.dumps(
        to_otlp(read_run_file_from_records()))


def read_run_file_from_records():
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "s.jsonl"
        write_jsonl(path, [user_prompt("u", 1)] + session_records()[2:])
        return read_run_file(path)[0]
