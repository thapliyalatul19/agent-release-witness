# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Agent transcripts as direct input: Claude Code sessions, Claude Code telemetry and Codex rollouts."""

import json
from decimal import Decimal

import pytest

from agentcostwitness import ingest
from agentcostwitness.cli import main
from agentcostwitness.measure import measure
from agentcostwitness.model import InputError
from trace_fixtures import codex_records, otel_lines, write_jsonl, write_session


def one_run(path, **kwargs):
    result = measure(ingest.load_dataset([path], **kwargs), None)
    assert len(result.runs) == 1, result.issues
    return result.runs[0]


def test_session_transcript_is_measured_with_cache_kept_separate(tmp_path):
    run = one_run(write_session(tmp_path))
    metrics = run.metrics
    assert metrics["model_calls"] == 6 and metrics["tool_calls"] == 4  # five calls and one advisor call
    assert metrics["cached_tokens"] == 1000 + 1200 + 1300 + 1400 + 500
    assert metrics["cache_write_tokens"] == 100 + 0 + 0 + 50 + 0
    # input is the total of plain input plus both cache counters, as the cost tool defines it
    assert metrics["input_tokens"] == (2 + 3 + 3 + 3 + 7 + 4000) + 5400 + 150
    assert metrics["output_tokens"] == 50 + 20 + 25 + 30 + 40 + 300
    assert metrics["wall_time_ms"] == Decimal(10_000)
    assert run.tools == {"Bash": 3, "Read": 1}
    assert run.task == ingest.DEFAULT_TASK_ID
    assert run.models["anthropic/synthetic-advisor"] == 1


def test_missing_measurements_stay_missing_not_zero(tmp_path):
    run = one_run(write_session(tmp_path))
    assert run.metrics["retries"] is None  # a transcript does not record model-call retries
    assert {(i.reason, i.metric) for i in run.issues} >= {("retry_instrumentation_missing", "retries")}


def test_task_id_names_the_task(tmp_path):
    assert one_run(write_session(tmp_path), task_id="refund-order").task == "refund-order"


def test_sub_agent_files_in_a_folder_do_not_become_runs_of_their_own(tmp_path):
    write_session(tmp_path, "s1")
    write_session(tmp_path, "s2")
    result = measure(ingest.load_dataset([tmp_path]), None)
    assert len(result.runs) == 2 and not result.issues
    assert {run.metrics["model_calls"] for run in result.runs} == {6}


def test_claude_code_otel_export_is_read_directly(tmp_path):
    path = tmp_path / "traces.jsonl"
    path.write_text("\n".join(otel_lines()) + "\n", encoding="utf-8")
    run = one_run(path, task_id="t")
    assert run.metrics["model_calls"] == 2 and run.metrics["tool_calls"] == 2
    assert run.metrics["input_tokens"] == (5 + 900 + 80) + (6 + 1000)
    assert run.metrics["cached_tokens"] == 1900 and run.metrics["cache_write_tokens"] == 80
    assert run.metrics["retries"] == 1 + 1  # attempt 2 on a model call, attempt 2 on a tool call
    assert run.metrics["wall_time_ms"] == Decimal(20_000)


def test_codex_rollout_is_read_directly_with_input_including_cache(tmp_path):
    path = tmp_path / "rollout-synthetic.jsonl"
    write_jsonl(path, codex_records())
    run = one_run(path)
    assert run.metrics["input_tokens"] == 2500 and run.metrics["cached_tokens"] == 1000
    assert run.metrics["output_tokens"] == 220 and run.metrics["model_calls"] == 2
    assert run.tools == {"exec": 1, "read_file": 1}


def test_input_format_can_be_forced_and_a_wrong_choice_is_named(tmp_path):
    path = tmp_path / "rollout.jsonl"
    write_jsonl(path, codex_records())
    assert one_run(path, input_format="codex").metrics["model_calls"] == 2
    with pytest.raises(InputError) as err:
        ingest.load_dataset([path], input_format="claude-code")
    assert "detected: codex-rollout; version field seen: 0.167.0-alpha.3.2" in str(err.value)
    with pytest.raises(InputError):
        ingest.load_dataset([path], input_format="nonsense")


def test_otlp_files_still_load_when_a_transcript_format_is_chosen_automatically(tmp_path):
    spans = {"resourceSpans": [{"resource": {"attributes": []}, "scopeSpans": [{"spans": [{
        "traceId": "a1" * 16, "spanId": "b2" * 8, "kind": 3, "startTimeUnixNano": "1", "endTimeUnixNano": "2",
        "attributes": []}]}]}]}
    path = tmp_path / "plain.json"
    path.write_text(json.dumps(spans), encoding="utf-8")
    assert len(ingest.load_dataset([path]).spans) == 1


def test_unreadable_transcript_gives_a_clear_error_without_contents(tmp_path):
    path = tmp_path / "rollout.jsonl"
    write_jsonl(path, codex_records()[:2])
    with pytest.raises(InputError) as err:
        ingest.load_dataset([path])
    assert "codex-rollout" in str(err.value) and "synthetic" not in str(err.value)


def write_side(directory, scale, count=3):
    for n in range(count):
        write_session(directory, session=f"00000000-0000-0000-0000-{scale:04d}{n:08d}", scale=scale)


def test_compare_folder_of_sessions_per_side_end_to_end(tmp_path, capsys):
    write_side(tmp_path / "base", 1)
    write_side(tmp_path / "cand", 10)
    policy = tmp_path / "policy.yaml"
    policy.write_bytes(b'schema_version: "1.0"\nlimits:\n  input_tokens:\n    max_increase_pct: 15\n')
    out = tmp_path / "out"
    code = main(["compare", "--baseline", str(tmp_path / "base"), "--candidate", str(tmp_path / "cand"),
                 "--policy", str(policy), "--out", str(out), "--hash-labels"])
    assert code == 1  # candidate sessions read far more cached input
    result = json.loads((out / "result.json").read_bytes())
    assert result["verdict"] == "OVER_BUDGET"
    assert result["summary"]["baseline_runs"] == 3 and result["summary"]["candidate_runs"] == 3
    task = result["tasks"][0]
    assert task["metrics"]["model_calls"]["baseline"]["median"] == 6
    assert task["metrics"]["cached_tokens"]["candidate"]["median"] > task["metrics"]["cached_tokens"]["baseline"]["median"]
    text = (out / "result.json").read_text() + (out / "report.html").read_text() + capsys.readouterr().out
    assert str(tmp_path) not in text and "synthetic-model" not in text  # labels stay pseudonymous
    assert len(result["sources"]["baseline"]["sha256"]) == 6  # three sessions plus three sub-agent files


def test_cli_task_id_and_format_flags(tmp_path):
    write_side(tmp_path / "base", 1)
    write_side(tmp_path / "cand", 1)
    out = tmp_path / "out"
    code = main(["compare", "--baseline", str(tmp_path / "base"), "--candidate", str(tmp_path / "cand"),
                 "--input-format", "claude-code", "--task-id", "my-task", "--show-labels", "--out", str(out)])
    assert code in (0, 1, 2)
    result = json.loads((out / "result.json").read_bytes())
    assert [t["task"] for t in result["tasks"]] == ["my-task"]
    assert main(["compare", "--baseline", str(tmp_path / "base"), "--candidate", str(tmp_path / "cand"),
                 "--task-id", "  ", "--out", str(tmp_path / "o2")]) == 64
