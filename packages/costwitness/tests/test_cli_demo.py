# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Exercise the delivered commands, exit contract, and offline demo artifacts."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from agentcostwitness.cli import main
from agentcostwitness.demo import run_demo


@pytest.fixture
def demo(tmp_path):
    out = tmp_path / "demo"
    run_demo(out, show_labels=True)
    return out


def compare_args(demo: Path, tmp_path: Path, candidate="clean", baseline="baseline") -> list[str]:
    return ["compare", "--baseline", str(demo / "inputs" / f"{baseline}.json"),
            "--candidate", str(demo / "inputs" / f"{candidate}.json"),
            "--prices", str(demo / "prices.yaml"), "--policy", str(demo / "policy.yaml"),
            "--out", str(tmp_path / "report")]


def test_demo_command_calibrates_real_reports_and_functional_checks(tmp_path, capsys):
    out = tmp_path / "demo"
    assert main(["demo", "--out", str(out), "--show-labels"]) == 0
    output = capsys.readouterr().out
    assert "Demo calibration: PASS" in output
    assert "INCONCLUSIVE" in output and "OVER_BUDGET" in output
    summary = json.loads((out / "demo-summary.json").read_bytes())
    assert summary["real_provider_calls"] == 0
    assert summary["calibration_passed"] is True
    assert all(case["functional_assertions_passed"] for case in summary["cases"])
    assert [case["comparison_exit_code"] for case in summary["cases"]] == [0, 1, 2]
    for case, verdict in (("clean", "PASS"), ("regressed", "OVER_BUDGET"), ("single", "INCONCLUSIVE")):
        result = json.loads((out / case / "result.json").read_bytes())
        assert result["verdict"] == verdict
        assert verdict in (out / case / "report.html").read_text()
    regression = json.loads((out / "regressed" / "result.json").read_bytes())
    cache = next(task for task in regression["tasks"] if task["task"] == "summarize-incident")
    assert cache["metrics"]["cost"]["baseline"]["median"] == 0.0168
    assert cache["metrics"]["cost"]["candidate"]["median"] == 0.0816
    assert cache["metrics"]["input_tokens"]["change_pct"] == 0
    assert "CACHE_HIT_LOSS" in {finding["code"] for finding in regression["findings"]}


@pytest.mark.parametrize("candidate,baseline,expected", [("clean", "baseline", 0), ("regressed", "baseline", 1),
                                                        ("single-candidate", "single-baseline", 2)])
def test_compare_exit_codes_and_artifacts(demo, tmp_path, capsys, candidate, baseline, expected):
    assert main(compare_args(demo, tmp_path, candidate, baseline)) == expected
    result = json.loads((tmp_path / "report" / "result.json").read_bytes())
    assert result["exit_code"] == expected
    assert result["verdict"] in capsys.readouterr().out
    assert (tmp_path / "report" / "report.html").is_file()
    if expected == 2:
        assert not any(finding["blocking"] for finding in result["findings"])


def test_single_sample_override_is_explicit(demo, tmp_path):
    assert main(compare_args(demo, tmp_path, "single-candidate", "single-baseline") + ["--allow-single-sample"]) == 1
    result = json.loads((tmp_path / "report" / "result.json").read_bytes())
    assert result["policy"]["allow_single_sample"] is True
    assert result["policy"]["effective_minimum_samples"] == 1
    assert all(task["sample_quality"] == "single_sample" for task in result["tasks"])


def test_default_outputs_pseudonymize_labels(demo, tmp_path, capsys):
    assert main(compare_args(demo, tmp_path, "regressed")) == 1
    data = (tmp_path / "report" / "result.json").read_text()
    html = (tmp_path / "report" / "report.html").read_text()
    terminal = capsys.readouterr().out
    for raw in ("route-ticket", "summarize-incident", "demo/demo-small", "lookup-routing", "demo.result", str(tmp_path)):
        assert raw not in data + html + terminal
    assert "task-" in data


def test_missing_prices_preserve_tokens_and_make_default_budget_inconclusive(demo, tmp_path):
    args = compare_args(demo, tmp_path)
    index = args.index("--prices")
    del args[index:index + 2]
    assert main(args) == 2
    result = json.loads((tmp_path / "report" / "result.json").read_bytes())
    assert result["prices"] is None
    assert all(task["metrics"]["input_tokens"]["candidate"]["median"] > 0 for task in result["tasks"])
    assert all(task["metrics"]["cost"]["candidate"]["median"] is None for task in result["tasks"])


def test_token_only_policy_works_without_price_file(demo, tmp_path):
    policy = tmp_path / "tokens.yaml"
    policy.write_bytes(b'schema_version: "1.0"\nlimits:\n  input_tokens:\n    max_increase_pct: 15\n')
    args = compare_args(demo, tmp_path)
    index = args.index("--prices")
    del args[index:index + 2]
    args[args.index("--policy") + 1] = str(policy)
    assert main(args) == 0


@pytest.mark.parametrize("args", [[], ["unknown"], ["compare"], ["demo", "--secret-value=DO_NOT_ECHO"]])
def test_usage_errors_are_64_without_echoing_arguments(args, capsys):
    assert main(args) == 64
    captured = capsys.readouterr()
    assert "DO_NOT_ECHO" not in captured.err
    assert "Traceback" not in captured.err


def test_missing_file_error_does_not_echo_path(demo, tmp_path, capsys):
    args = compare_args(demo, tmp_path)
    args[args.index("--baseline") + 1] = str(tmp_path / "PRIVATE-CUSTOMER.json")
    assert main(args) == 64
    assert "PRIVATE-CUSTOMER" not in capsys.readouterr().err


def test_invalid_usage_counter_does_not_emit_trace_contents(demo, tmp_path, capsys):
    source = demo / "inputs" / "clean.json"
    data = json.loads(source.read_bytes())
    span = data["resourceSpans"][0]["scopeSpans"][0]["spans"][1]
    span["attributes"].append({"key": "gen_ai.input.messages", "value": {"stringValue": "DO-NOT-REPORT-PAYLOAD"}})
    for attribute in span["attributes"]:
        if attribute["key"] == "gen_ai.usage.input_tokens":
            attribute["value"] = {"intValue": "-1"}
    source.write_bytes(json.dumps(data).encode())
    assert main(compare_args(demo, tmp_path)) == 64
    assert "DO-NOT-REPORT-PAYLOAD" not in capsys.readouterr().err
    assert not (tmp_path / "report" / "result.json").exists()


def test_existing_report_is_preserved_without_overwrite(demo, tmp_path):
    args = compare_args(demo, tmp_path)
    assert main(args) == 0
    before = (tmp_path / "report" / "result.json").read_bytes()
    args[args.index("--candidate") + 1] = str(demo / "inputs" / "regressed.json")
    assert main(args) == 64
    assert (tmp_path / "report" / "result.json").read_bytes() == before
    unrelated = tmp_path / "report" / "keep.txt"
    unrelated.write_bytes(b"keep this")
    assert main(args + ["--overwrite"]) == 1
    assert unrelated.read_bytes() == b"keep this"


def test_report_cannot_overwrite_explicit_input(demo, tmp_path):
    target = tmp_path / "result.json"
    target.write_bytes((demo / "inputs" / "baseline.json").read_bytes())
    before = target.read_bytes()
    args = compare_args(demo, tmp_path)
    args[args.index("--baseline") + 1] = str(target)
    args[args.index("--out") + 1] = str(tmp_path)
    assert main(args + ["--overwrite"]) == 64
    assert target.read_bytes() == before


def test_report_output_inside_input_directory_is_rejected(demo, tmp_path):
    args = compare_args(demo, tmp_path)
    args[args.index("--baseline") + 1] = str(demo / "inputs")
    args[args.index("--out") + 1] = str(demo / "inputs" / "report")
    assert main(args) == 64


def test_empty_trace_document_is_inconclusive_not_pass(demo, tmp_path):
    empty = tmp_path / "empty.json"
    empty.write_bytes(b'{"resourceSpans": []}')
    args = compare_args(demo, tmp_path)
    args[args.index("--baseline") + 1] = str(empty)
    assert main(args) == 2


def test_demo_refuses_to_overwrite_existing_user_files(tmp_path):
    folder = tmp_path / "existing"
    folder.mkdir()
    private = folder / "notes.txt"
    private.write_bytes(b"user content")
    assert main(["demo", "--out", str(folder)]) == 64
    assert private.read_bytes() == b"user content"


def test_module_entry_point_propagates_nonzero_comparison_exit(demo, tmp_path):
    env = dict(os.environ)
    # PYTHONPATH is already provided by the source-test runner; installed-wheel
    # verification runs the same command without that variable.
    completed = subprocess.run([sys.executable, "-m", "agentcostwitness", *compare_args(demo, tmp_path, "regressed")],
                               env=env, text=True, capture_output=True, check=False)
    assert completed.returncode == 1, completed.stderr
    assert "OVER_BUDGET" in completed.stdout

