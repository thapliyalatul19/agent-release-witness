# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

from copy import deepcopy
from decimal import Decimal
from html.parser import HTMLParser

import pytest

from agentcostwitness.model import FINDING_CODES, METRICS
from agentcostwitness.report import render_html, render_terminal


def _stats(value=3, missing=0):
    return {"n": 3 if value is not None else 0, "missing": missing,
            "median": value, "min": value, "max": value,
            "p25": value, "p75": value}


def _result():
    comparisons = {
        metric: {"baseline": _stats(3), "candidate": _stats(6),
                 "change_pct": 100, "change_kind": "relative", "ranges_overlap": False}
        for metric in METRICS
    }
    comparisons["cost"]["baseline"] = _stats(0.002)
    comparisons["cost"]["candidate"] = _stats(0.004)
    comparisons["cache_hit_ratio"]["baseline"] = _stats(0.75)
    comparisons["cache_hit_ratio"]["candidate"] = _stats(0.1)
    comparisons["cache_hit_ratio"]["change_pct"] = -86.666666
    return {
        "schema_version": "1.0", "tool": "agentcostwitness", "tool_version": "0.1.0",
        "verdict": "OVER_BUDGET", "exit_code": 1,
        "summary": {"matched_tasks": 1, "unmatched_baseline": 0, "unmatched_candidate": 0,
                    "baseline_runs": 3, "candidate_runs": 3,
                    "blocking_findings": 1, "inconclusive_findings": 0},
        "prices": {"as_of": "2026-11-17", "currency": "USD", "sha256": "a" * 64,
                   "missing_cache": "unknown"},
        "policy": {"minimum_samples": 3, "allow_single_sample": False,
                   "limits": {"cost": {"max_increase_pct": 15}, "model_calls": {"max": 40}}},
        "tasks": [{"task": "task-123", "status": "matched", "baseline_samples": 3,
                   "candidate_samples": 3, "sample_quality": "repeated", "metrics": comparisons,
                   "models": {"baseline": ["model-a"], "candidate": ["model-a"]},
                   "tools": {"baseline": ["tool-a"], "candidate": ["tool-a"]}}],
        "findings": [{"code": "BUDGET_EXCEEDED", "severity": "error", "task": "task-123",
                      "baseline": 0.002, "candidate": 0.004, "change_pct": 100,
                      "metric": "cost", "message": "Median cost exceeds the configured 15% increase.",
                      "blocking": True, "inconclusive": False, "evidence": {}}],
    }


class _Markup(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags = []
        self.attributes = []
        self.text = []

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        self.attributes.extend(attrs)

    def handle_data(self, data):
        self.text.append(data)


def test_reports_render_all_requested_metrics_and_real_values():
    result = _result()
    terminal = render_terminal(result)
    document = render_html(result)
    for label in ("Input tokens", "Output tokens", "Cache-read tokens", "Cache-write tokens",
                  "Model calls", "Tool calls", "Explicit retries", "Wall time (ms)",
                  "Text-token cost", "Input tokens / model call", "Cache-read ratio",
                  "Maximum same-tool calls"):
        assert label in terminal
        assert label in document
    for value in ("USD 0.002000", "USD 0.004000", "+100.0%", "2026-11-17"):
        assert value in terminal
        assert value in document
    assert "IQR" in document
    assert "min 0.002000" in document
    assert "median [observed min..max]" in terminal
    assert "no pooled average" in document
    assert "per-run maximum" in document


@pytest.mark.parametrize("verdict,exit_code,label", [
    ("PASS", 0, "Within budget"),
    ("OVER_BUDGET", 1, "Over budget"),
    ("INCONCLUSIVE", 2, "Inconclusive"),
])
def test_verdict_and_exit_are_visible(verdict, exit_code, label):
    result = _result()
    result.update(verdict=verdict, exit_code=exit_code)
    assert label in render_html(result)
    assert f"{verdict} | exit {exit_code}" in render_terminal(result)


def test_html_is_standalone_and_non_executable():
    document = render_html(_result())
    parsed = _Markup()
    parsed.feed(document)
    assert "html" in parsed.tags and "table" in parsed.tags and "caption" in parsed.tags
    assert "script" not in parsed.tags and "iframe" not in parsed.tags
    assert not any(name in {"src", "href", "onclick", "onerror"} for name, _ in parsed.attributes)
    assert "Content-Security-Policy" in document
    assert "@media(max-width:760px)" in document
    assert 'scope="row"' in document
    assert 'scope="col"' in document


def test_unknown_is_not_zero_and_single_sample_is_named():
    result = _result()
    result["prices"] = None
    task = result["tasks"][0]
    task["sample_quality"] = "single_sample"
    task["baseline_samples"] = task["candidate_samples"] = 1
    task["metrics"]["cost"] = {"baseline": _stats(None, 1), "candidate": _stats(None, 1),
                               "change_pct": None, "change_kind": "unknown", "ranges_overlap": None}
    terminal = render_terminal(result)
    document = render_html(result)
    assert "No price file supplied" in document
    assert "unknown (known=0, missing=1)" in terminal
    assert "Single sample" in terminal
    assert "A single run is a single sample" in document
    assert "explicit single-sample override" in document
    assert "USD 0.000000" not in document


def test_unmatched_tasks_are_separate_and_have_no_comparison_percentage():
    result = _result()
    task = result["tasks"][0]
    task["status"] = "candidate_only"
    task["sample_quality"] = "unmatched"
    task["baseline_samples"] = 0
    result["summary"]["matched_tasks"] = 0
    result["summary"]["unmatched_candidate"] = 1
    terminal = render_terminal(result)
    document = render_html(result)
    assert "No tasks can be compared" in document
    assert "Unmatched tasks" in document
    assert "Measurements only; this task is unmatched" in document
    assert "Excluded from all matched-task comparisons" in document
    assert "+100.0%" not in document
    assert "+100.0%" not in terminal


def test_escaping_and_terminal_control_removal():
    result = _result()
    attack = '<img src="remote" onerror="alert(1)">\x1b[31m\n\x07\u202e\u2028\ud800'
    task = result["tasks"][0]
    task["task"] = attack
    task["models"]["candidate"] = [attack]
    task["tools"]["baseline"] = [attack]
    result["findings"][0]["task"] = attack
    result["findings"][0]["message"] = attack
    result["prices"]["as_of"] = attack
    result["prices"]["currency"] = attack
    result["prices"]["sha256"] = attack
    document = render_html(result)
    parsed = _Markup()
    parsed.feed(document)
    assert "img" not in parsed.tags
    assert not any(name == "onerror" for name, _ in parsed.attributes)
    assert "&lt;img" in document
    assert "&quot;remote&quot;" in document
    terminal = render_terminal(result)
    assert "\x1b" not in terminal
    assert "\x07" not in terminal
    assert "\u202e" not in terminal
    assert "\u2028" not in terminal
    assert "\ud800" not in terminal
    document.encode("utf-8")
    assert '[31m' not in terminal


def test_unrecognized_fields_and_evidence_payload_are_never_dumped():
    result = _result()
    marker = "PAYLOAD_SHOULD_NEVER_APPEAR"
    result["raw_trace"] = marker
    result["source_path"] = marker
    result["findings"][0]["evidence"]["prompt"] = marker
    result["tasks"][0]["raw_attributes"] = {"prompt": marker}
    assert marker not in render_html(result)
    assert marker not in render_terminal(result)


def test_empty_comparison_and_global_findings():
    result = _result()
    result["tasks"] = []
    result["findings"] = [{"code": "NO_MATCHED_TASKS", "severity": "warning", "task": None,
                            "message": "No comparable tasks were recorded.", "blocking": False,
                            "inconclusive": True, "baseline": None, "candidate": None,
                            "change_pct": None, "metric": None, "evidence": {}}]
    document = render_html(result)
    assert "No comparable tasks were recorded" in document
    assert "Comparison findings" in document
    assert "No tasks can be compared" in document
    assert "NO_MATCHED_TASKS" in render_terminal(result)


@pytest.mark.parametrize("code", FINDING_CODES)
def test_every_finding_code_renders_without_unknown_titles(code):
    result = _result()
    result["findings"][0]["code"] = code
    document = render_html(result)
    assert code in document
    assert "<h4>Observation" not in document
    assert code in render_terminal(result)


def test_zero_baseline_is_not_printed_as_infinity():
    result = _result()
    comparison = result["tasks"][0]["metrics"]["cost"]
    comparison["baseline"] = _stats(0)
    comparison["change_pct"] = None
    comparison["change_kind"] = "from_zero"
    assert "from zero" in render_html(result)
    assert "from zero" in render_terminal(result)
    assert "inf%" not in render_html(result)


def test_partial_measurement_coverage_and_overlap_are_visible():
    result = _result()
    comparison = result["tasks"][0]["metrics"]["input_tokens"]
    comparison["baseline"]["missing"] = 1
    comparison["ranges_overlap"] = True
    assert "missing=1" in render_terminal(result)
    assert "missing 1" in render_html(result)
    assert "Observed ranges overlap" in render_html(result)


def test_renderer_does_not_mutate_result():
    result = _result()
    before = deepcopy(result)
    render_html(result)
    render_terminal(result)
    assert result == before


def test_decimal_and_tiny_cost_render_without_rounding_to_zero():
    result = _result()
    result["tasks"][0]["metrics"]["cost"]["candidate"] = _stats(Decimal("0.00000001"))
    assert "USD 1e-08" in render_terminal(result)
    assert "USD 1e-08" in render_html(result)


def test_safe_defaults_and_no_findings():
    assert "INCONCLUSIVE" in render_terminal({})
    assert "No tasks can be compared" in render_html({})
    result = _result()
    result["findings"] = []
    assert "No budget violations" in render_terminal(result)
