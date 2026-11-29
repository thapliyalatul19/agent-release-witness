# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Folders of transcripts: date ranges, filters, seeded samples, session start, mix shift, summary."""

import json
from decimal import Decimal
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from agentcostwitness import ingest
from agentcostwitness.cli import main
from agentcostwitness.measure import measure
from agentcostwitness.model import InputError
from agentcostwitness.scan import MAX_UNUSABLE_SHARE, Filters, scan_side
from agentcostwitness.summary import render_summary, summarise
from transcript_cohorts import PROMPT_MARKER, mix_cohorts, mix_shift_result, session_file, set_mtime, zero_call_file

SCHEMA = json.loads((Path(__file__).resolve().parents[1] / "docs" / "result.schema.json").read_text(encoding="utf-8"))
VALIDATOR = Draft202012Validator(SCHEMA, format_checker=FormatChecker())
POLICY = b'schema_version: "1.0"\nlimits:\n  input_tokens:\n    max_increase_pct: 15\n'


def compare(tmp_path, *extra, base=None, cand=None, policy=POLICY, capsys=None):
    policy_path = tmp_path / "policy.yaml"
    policy_path.write_bytes(policy)
    out = tmp_path / "out"
    argv = ["compare", "--baseline", str(base or tmp_path / "base"), "--candidate", str(cand or tmp_path / "cand"),
            "--policy", str(policy_path), "--out", str(out), "--overwrite", *extra]
    code = main(argv)
    return code, json.loads((out / "result.json").read_text(encoding="utf-8")), out


def first_call_total(scale):
    return 2 + 100 + 1000 * scale  # plain + cache write + cache read of the synthetic first call


def test_streamed_runs_measure_exactly_like_the_trace_path(tmp_path):
    session_file(tmp_path, 1, scale=3, subagent_calls=2)
    scan = scan_side([tmp_path], filters=Filters(), task_id=None)
    streamed = scan.rows[0].run
    reference = measure(ingest.load_dataset([tmp_path]), None).runs[0]
    for name, value in reference.metrics.items():
        if not name.startswith("first_call"):
            assert streamed.metrics[name] == value, name
    assert streamed.models == reference.models and streamed.tools == reference.tools


def test_session_start_is_the_first_main_call_with_each_cache_kind_apart(tmp_path):
    session_file(tmp_path, 1, scale=4, subagent_calls=1)
    run = scan_side([tmp_path], filters=Filters()).rows[0].run
    assert run.metrics["first_call_input"] == 2
    assert run.metrics["first_call_cache_write"] == 100
    assert run.metrics["first_call_cache_read"] == 4000
    assert run.metrics["first_call_tokens"] == first_call_total(4)  # a sub-agent call never counts as the start


def test_session_start_can_carry_a_budget(tmp_path):
    for n in range(3):
        session_file(tmp_path / "base", n, scale=1)
        session_file(tmp_path / "cand", n + 10, scale=3)
    budget = b'schema_version: "1.0"\nlimits:\n  first_call_tokens:\n    max_increase_pct: 10\n'
    code, result, _ = compare(tmp_path, policy=budget)
    assert code == 1
    blocked = [f for f in result["findings"] if f["code"] == "BUDGET_EXCEEDED"]
    assert blocked and blocked[0]["metric"] == "first_call_tokens"
    assert blocked[0]["baseline"] == first_call_total(1) and blocked[0]["candidate"] == first_call_total(3)
    VALIDATOR.validate(result)


def test_date_range_selects_runs_of_one_folder_per_side(tmp_path):
    folder = tmp_path / "all"
    for n, day in enumerate((2, 2, 2, 5, 5, 5, 9, 9)):
        path = session_file(folder, n, day=day, scale=1 if day < 9 else 7)
        set_mtime(path, day)
    code, result, _ = compare(tmp_path, "--baseline-since", "2026-01-01", "--baseline-until", "2026-01-05",
                              "--candidate-since", "2026-01-09", "--candidate-until", "2026-01-09",
                              base=folder, cand=folder, policy=POLICY)
    assert result["summary"]["baseline_runs"] == 6 and result["summary"]["candidate_runs"] == 2
    window = result["selection"]["candidate"]["filters"]
    assert window == {"since": "2026-01-09", "until": "2026-01-09"}
    # the until day is inclusive for the whole UTC day
    scan = scan_side([folder], filters=Filters(until=ingest_day("2026-01-05")))
    assert len(scan.rows) == 6


def ingest_day(text):
    from agentcostwitness.scan import parse_day
    return parse_day(text, "date")


def test_bad_dates_are_input_errors(tmp_path, capsys):
    session_file(tmp_path, 1)
    code = main(["summary", str(tmp_path), "--since", "yesterday"])
    assert code == 64
    assert "yesterday" not in capsys.readouterr().err
    with pytest.raises(InputError):
        Filters(since=ingest_day("2026-02-01"), until=ingest_day("2026-01-01"))


def test_filters_pick_like_for_like_runs(tmp_path):
    folder = tmp_path / "proj-alpha"
    session_file(folder, 1, entrypoint="cli", model="synthetic-model-a", calls=3)
    session_file(folder, 2, entrypoint="ide", model="synthetic-model-a", calls=3)
    session_file(folder, 3, entrypoint="cli", model="synthetic-model-c", calls=3)
    session_file(folder, 4, entrypoint="cli", model="synthetic-model-a", calls=8)
    session_file(tmp_path / "proj-beta", 5, entrypoint="cli", model="synthetic-model-a", calls=3)
    root = [tmp_path]
    assert len(scan_side(root, filters=Filters()).rows) == 5
    assert len(scan_side(root, filters=Filters(projects=("ALPHA",))).rows) == 4
    assert len(scan_side(root, filters=Filters(entrypoints=("ide",))).rows) == 1
    assert len(scan_side(root, filters=Filters(models=("model-c",))).rows) == 1
    shape = scan_side(root, filters=Filters(min_calls=5))
    assert [row.calls for row in shape.rows] == [8] and shape.filtered["model_calls_below_minimum"] == 4
    assert len(scan_side(root, filters=Filters(max_calls=3)).rows) == 4
    combined = scan_side(root, filters=Filters(projects=("alpha",), entrypoints=("cli",), models=("model-a",), max_calls=3))
    assert len(combined.rows) == 1


def test_no_file_cap_for_transcripts(tmp_path):
    for n in range(300):  # the OTLP reader stops at 256 files per side
        session_file(tmp_path / "base", n, calls=1)
    scan = scan_side([tmp_path / "base"], filters=Filters())
    assert len(scan.rows) == 300 and scan.files_found == 300


def test_sample_is_seeded_stated_and_repeatable(tmp_path, capsys):
    for n in range(40):
        session_file(tmp_path / "base", n, scale=1 + n % 5)
        session_file(tmp_path / "cand", 100 + n, scale=1 + n % 5)
    one = scan_side([tmp_path / "base"], filters=Filters(sample=10, seed=7))
    again = scan_side([tmp_path / "base"], filters=Filters(sample=10, seed=7))
    other = scan_side([tmp_path / "base"], filters=Filters(sample=10, seed=8))
    keys = lambda scan: [row.run.trace_id for row in scan.rows]  # noqa: E731
    assert len(one.rows) == 10 and keys(one) == keys(again) and keys(one) != keys(other)
    assert one.sample_info == {"requested": 10, "seed": 7, "eligible_files": 40, "examined_files": 10, "kept": 10,
                               "complete": True}
    code, result, _ = compare(tmp_path, "--sample", "10", "--seed", "3")
    assert result["selection"]["baseline"]["sample"]["seed"] == 3 and result["summary"]["baseline_runs"] == 10
    printed = capsys.readouterr().out
    assert "SAMPLE of 10 run(s) (asked 10, seed 3)" in printed
    VALIDATOR.validate(result)


def test_zero_call_files_are_counted_once_and_do_not_make_the_run_inconclusive(tmp_path, capsys):
    for n in range(6):
        session_file(tmp_path / "base", n, scale=1)
        session_file(tmp_path / "cand", n + 20, scale=1)
    for n in range(2):
        zero_call_file(tmp_path / "base", n)
    for n in range(2):
        zero_call_file(tmp_path / "cand", n)
    (tmp_path / "base" / "notes.json").write_text('{"hello": 1}', encoding="utf-8")
    code, result, _ = compare(tmp_path)
    assert code == 0 and result["verdict"] == "PASS", result["findings"]
    assert not [f for f in result["findings"] if f["inconclusive"]]
    base = result["selection"]["baseline"]
    assert base["skipped"] == {"no_model_call": 2, "not_readable_transcript": 1}
    text = capsys.readouterr().out
    assert text.count("baseline: 2 file(s) had no model call and were skipped.") == 1
    assert text.count("candidate: 2 file(s) had no model call and were skipped.") == 1
    assert text.count("1 file(s) were not readable agent transcripts") == 1
    VALIDATOR.validate(result)


def test_a_side_with_mostly_unusable_files_is_inconclusive(tmp_path):
    for n in range(3):
        session_file(tmp_path / "base", n)
        session_file(tmp_path / "cand", n + 20)
    for n in range(4):  # 4 of 7 opened files on the candidate side hold no model call
        zero_call_file(tmp_path / "cand", n)
    assert 4 / 7 > MAX_UNUSABLE_SHARE
    code, result, _ = compare(tmp_path)
    assert code == 2 and result["verdict"] == "INCONCLUSIVE"
    gap = [f for f in result["findings"] if f["evidence"].get("reason") == "too_many_unusable_files"]
    assert len(gap) == 1 and gap[0]["evidence"]["side"] == "candidate"
    assert gap[0]["evidence"]["threshold"] == MAX_UNUSABLE_SHARE


def test_transcript_names_are_readable_by_default_and_hashed_on_request(tmp_path, capsys):
    for n in range(3):
        session_file(tmp_path / "base" / "proj-alpha", n, model="synthetic-model-a")
        session_file(tmp_path / "cand" / "proj-alpha", n + 10, model="synthetic-model-a")
    _, result, out = compare(tmp_path)
    shown = (out / "result.json").read_text() + capsys.readouterr().out
    assert "transcript-task" in shown and "synthetic-model-a" in shown and "Bash" in shown
    assert PROMPT_MARKER not in shown and str(tmp_path) not in shown
    _, hashed, out = compare(tmp_path, "--hash-labels")
    text = (out / "result.json").read_text() + capsys.readouterr().out
    assert "synthetic-model-a" not in text and "transcript-task" not in text and "Bash" not in text
    assert "proj-alpha" not in text and "model-" in text  # project and model names are aliases, not blanks


def test_hashed_mix_tables_do_not_leak_group_names(tmp_path, capsys):
    base, cand = mix_cohorts(tmp_path)
    out = tmp_path / "hashed"
    main(["compare", "--baseline", str(base), "--candidate", str(cand), "--out", str(out), "--hash-labels"])
    text = (out / "result.json").read_text(encoding="utf-8") + (out / "report.html").read_text(encoding="utf-8") + capsys.readouterr().out
    assert "Mix by entrypoint" in text and "entrypoint-" in text
    rows = [line.strip().split()[0] for line in text.splitlines() if line.startswith("  ") and "->" in line and "%" in line]
    assert rows and all(row.startswith("entrypoint-") for row in rows)  # no row is labelled cli or ide
    assert '"group": "cli"' not in text and '"group": "ide"' not in text


def test_mix_shift_is_flagged_when_the_overall_change_is_the_mix(tmp_path, capsys):
    result = mix_shift_result(tmp_path)
    task = result["tasks"][0]
    start = task["metrics"]["first_call_tokens"]
    assert start["change_pct"] < -50  # a large "saving" overall
    by_entry = next(m for m in task["mix_shift"] if m["key"] == "entrypoint" and m["metric"] == "first_call_tokens")
    assert by_entry["explained_by_mix"] and by_entry["status"] == "mostly_explained_by_mix"
    assert abs(by_entry["mix_adjusted_change_pct"]) < 1  # within an entry point nothing moved
    assert by_entry["largest_share_move"] == pytest.approx(0.5)
    assert {g["group"] for g in by_entry["groups"]} == {"cli", "ide"}
    finding = next(f for f in result["findings"] if f["code"] == "MIX_SHIFT" and f["metric"] == "first_call_tokens")
    assert finding["inconclusive"] and not finding["blocking"] and finding["evidence"]["key"] == "entrypoint"
    assert result["verdict"] != "PASS"
    VALIDATOR.validate(result)
    assert "MOSTLY EXPLAINED BY THE MIX" in (tmp_path / "mix-out" / "report.html").read_text()


def test_no_mix_shift_finding_when_the_mix_is_the_same_or_the_change_is_real(tmp_path):
    same = mix_shift_result(tmp_path / "same", flipped=False)
    assert not [f for f in same["findings"] if f["code"] == "MIX_SHIFT"]
    assert "mix_shift" not in same["tasks"][0]
    # a real within-group change on an unchanged mix is a regression, not a mix effect
    for n in range(6):
        session_file(tmp_path / "real" / "base", n, scale=1)
        session_file(tmp_path / "real" / "cand", n + 10, scale=5)
    code, result, _ = compare(tmp_path / "real", base=tmp_path / "real" / "base", cand=tmp_path / "real" / "cand")
    assert not [f for f in result["findings"] if f["code"] == "MIX_SHIFT"]


def _two_group_sides(tmp_path, base_counts, cand_counts, base_scales, cand_scales):
    base, cand = tmp_path / "b", tmp_path / "c"
    n = 0
    for side, counts, scales in ((base, base_counts, base_scales), (cand, cand_counts, cand_scales)):
        for entry, count, scale in zip(("cli", "ide"), counts, scales):
            for _ in range(count):
                n += 1
                session_file(side, n, scale=scale, entrypoint=entry)
    return base, cand


def test_a_mix_flip_that_hides_a_real_regression_is_flagged_with_the_within_group_numbers(tmp_path):
    # the dear group doubles, yet the overall median falls because the cheap group became the majority
    base, cand = _two_group_sides(tmp_path, (3, 9), (9, 3), (1, 10), (1, 20))
    code, result, _ = compare(tmp_path, base=base, cand=cand)
    item = next(m for m in result["tasks"][0]["mix_shift"] if m["key"] == "entrypoint" and m["metric"] == "first_call_tokens")
    assert item["overall"]["change_pct"] < -50 and item["mix_adjusted_change_pct"] > 50
    assert item["explained_by_mix"]  # opposite sign: the overall saving is not real


def test_a_moved_mix_with_a_small_overall_change_is_reported_but_not_called_mix(tmp_path):
    base, cand = _two_group_sides(tmp_path, (4, 8), (6, 6), (10, 11), (10, 11))
    code, result, _ = compare(tmp_path, base=base, cand=cand)
    item = next(m for m in result["tasks"][0]["mix_shift"] if m["key"] == "entrypoint" and m["metric"] == "first_call_tokens")
    assert item["mix_differs"] and abs(item["overall"]["change_pct"]) < 5
    assert not item["explained_by_mix"] and item["status"] == "within_group_change_reported"
    assert not [f for f in result["findings"] if f["code"] == "MIX_SHIFT"]


def test_groups_that_never_meet_across_sides_are_not_compared(tmp_path):
    for n in range(6):
        session_file(tmp_path / "base", n)  # project "base"
        session_file(tmp_path / "cand", n + 10)  # project "cand": the two names are disjoint
    code, result, _ = compare(tmp_path)
    keys = {m["key"] for m in result["tasks"][0].get("mix_shift", [])}
    assert "project" not in keys


def test_summary_counts_reconcile_and_group_by_every_key(tmp_path, capsys):
    session_file(tmp_path / "proj-a", 1, entrypoint="cli", model="synthetic-model-a", scale=2, subagent_calls=2)
    session_file(tmp_path / "proj-a", 2, entrypoint="ide", model="synthetic-model-a", scale=2)
    session_file(tmp_path / "proj-b", 3, entrypoint="cli", model="synthetic-model-c", scale=2, calls=5)
    scan = scan_side([tmp_path], filters=Filters())
    total_calls = sum(row.calls for row in scan.rows)
    for by in ("project", "model", "kind", "entrypoint"):
        report = summarise(scan, by=by)
        assert sum(g["model_calls"] for g in report["groups"]) == total_calls == report["overall"]["model_calls"], by
        for part in ("plain_input", "cache_write", "cache_read", "output"):
            assert sum(g["tokens"][part] for g in report["groups"]) == report["overall"]["tokens"][part], (by, part)
        text = render_summary(report)
        assert PROMPT_MARKER not in text and str(tmp_path) not in text
    kinds = {g["group"]: g for g in summarise(scan, by="kind")["groups"]}
    assert set(kinds) == {"main", "sub-agent"} and kinds["sub-agent"]["model_calls"] == 2
    assert kinds["sub-agent"]["session_start"]["total"]["median"] == 5 + 0 + 20000  # a sub-agent's own first call
    projects = {g["group"]: g for g in summarise(scan, by="project")["groups"]}
    assert projects["proj-a"]["runs"] == 2 and projects["proj-b"]["runs"] == 1
    assert projects["proj-a"]["session_start"]["total"]["median"] == first_call_total(2)
    assert projects["proj-a"]["sub_agent_share_of_tokens"] > 0 and projects["proj-b"]["sub_agent_share_of_tokens"] == 0
    assert projects["proj-b"]["tokens_per_call"]["input_side_median"] is not None


def test_summary_command_writes_counts_only_and_json(tmp_path, capsys):
    session_file(tmp_path / "proj-a", 1, subagent_calls=1)
    out = tmp_path / "summary.json"
    code = main(["summary", str(tmp_path), "--by", "kind", "--json", str(out), "--top", "3"])
    assert code == 0
    printed = capsys.readouterr().out
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["by"] == "kind" and data["top_runs"]
    for text in (printed, out.read_text(encoding="utf-8")):
        assert PROMPT_MARKER not in text and "synthetic task text" not in text
    assert "Session start" in printed and "Top 1 runs by tokens" in printed


def test_top_runs_carry_a_mechanical_reason(tmp_path):
    session_file(tmp_path, 1, hours=30, calls=4)  # open for 30 hours
    session_file(tmp_path, 2, calls=4, scale=300, subagent_calls=0)  # long context: 300k cache read per call
    session_file(tmp_path, 3, calls=4, subagent_calls=12)  # fan-out
    session_file(tmp_path, 4, calls=3)
    scan = scan_side([tmp_path], filters=Filters())
    report = summarise(scan, top=4)
    all_reasons = " | ".join(item["reason"] for item in report["top_runs"])
    assert "long-lived: 30.0 h" in all_reasons
    assert "long context: median" in all_reasons
    assert "fan-out:" in all_reasons and "sub-agent file(s)" in all_reasons
    assert "no single dominant factor" in all_reasons
    assert report["top_runs"][0]["tokens"] >= report["top_runs"][-1]["tokens"]


def test_filters_on_an_otlp_side_are_refused(tmp_path):
    spans = {"resourceSpans": [{"scopeSpans": [{"spans": [{
        "traceId": "a1" * 16, "spanId": "b2" * 8, "kind": 3, "startTimeUnixNano": "1", "endTimeUnixNano": "2",
        "attributes": []}]}]}]}
    (tmp_path / "plain.json").write_text(json.dumps(spans), encoding="utf-8")
    assert main(["compare", "--baseline", str(tmp_path / "plain.json"), "--candidate", str(tmp_path / "plain.json"),
                 "--out", str(tmp_path / "o"), "--project", "x"]) == 64


def test_summary_shows_the_largest_groups_and_rolls_up_the_rest(tmp_path, capsys):
    for n in range(6):
        session_file(tmp_path / f"proj-{n}", n, calls=2 + n)
    out = tmp_path / "all.json"
    assert main(["summary", str(tmp_path), "--max-groups", "2", "--top", "0", "--json", str(out)]) == 0
    printed = capsys.readouterr().out
    assert "and 4 more project group(s) with 4 run(s)" in printed
    assert len(json.loads(out.read_text(encoding="utf-8"))["groups"]) == 6  # the JSON keeps every group


def test_a_side_that_mixes_transcripts_and_otlp_exports_is_refused(tmp_path, capsys):
    session_file(tmp_path / "base", 1)
    spans = {"resourceSpans": [{"scopeSpans": [{"spans": [{
        "traceId": "a1" * 16, "spanId": "b2" * 8, "kind": 3, "startTimeUnixNano": "1", "endTimeUnixNano": "2",
        "attributes": []}]}]}]}
    (tmp_path / "base" / "export.json").write_text(json.dumps(spans), encoding="utf-8")
    session_file(tmp_path / "cand", 2)
    code = main(["compare", "--baseline", str(tmp_path / "base"), "--candidate", str(tmp_path / "cand"),
                 "--out", str(tmp_path / "out")])
    assert code == 64 and "mixes agent transcripts with OTLP" in capsys.readouterr().err


def test_the_local_time_parser_and_cache_accounting_label_match_the_reader():
    from agent_release_witness.traces import model as reader
    from agentcostwitness import scan
    assert scan.INPUT_INCLUDES_CACHE == reader.INPUT_INCLUDES_CACHE
    for text in ("2026-01-03T10:00:02.500Z", "2026-01-03T10:00:02+02:00", "2026-01-03 10:00:02", "2026-01-03T10:00:02.123456789-07:00"):
        assert scan._stamp_ns(text) == reader.iso_to_ns(text), text
    assert scan._stamp_ns("not a time") is None


def test_codex_session_start_follows_the_reader_accounting(tmp_path):
    from trace_fixtures import codex_records, write_jsonl
    from agent_release_witness.traces import read_run_file
    path = tmp_path / "rollout-synthetic.jsonl"
    write_jsonl(path, codex_records())
    row = scan_side([path], filters=Filters()).rows[0]
    first = read_run_file(path)[0].model_calls[0]
    assert row.run.metrics["first_call_tokens"] == first.total_input_tokens
    assert row.run.metrics["first_call_cache_read"] == first.cache_read_tokens
    assert row.run.metrics["first_call_cache_write"] == first.cache_creation_tokens  # as the reader reports it
    assert row.run.metrics["first_call_input"] == first.input_tokens - first.cache_read_tokens
    assert row.project == "(none)" and row.entrypoint == "unknown"
