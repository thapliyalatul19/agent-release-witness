# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Budget decisions from measured spans, including incomplete and noisy cohorts."""

from dataclasses import replace
from decimal import Decimal
from html.parser import HTMLParser
import json

import pytest

from agentcostwitness.compare import compare
from agentcostwitness.config import Policy, load_policy
from agentcostwitness.measure import TASK_ATTRIBUTE
from agentcostwitness.model import FINDING_CODES
from agentcostwitness.report import render_html, render_terminal

from test_measure import dataset, make_trace, prices
from transcript_cohorts import mix_shift_result


def cohort(start, counts=(1, 1, 1), **kwargs):
    return dataset(*(make_trace(start + index, calls=count, **kwargs) for index, count in enumerate(counts)))


def run_comparison(base=None, cand=None, *, policy=None, book=None, show=False):
    return compare(base or cohort(1), cand or cohort(101),
                   prices=prices() if book is None else book,
                   policy=load_policy(None) if policy is None else policy,
                   show_labels=show)


def policy_for(metric, *, cap=None, percent=None, single=False, unmatched="inconclusive"):
    rules = {}
    if cap is not None:
        rules["max"] = Decimal(str(cap))
    if percent is not None:
        rules["max_increase_pct"] = Decimal(str(percent))
    return Policy(3, single, unmatched, {metric: rules})


def codes(result):
    return {finding["code"] for finding in result["findings"]}


def budget_findings(result):
    return [finding for finding in result["findings"] if finding["code"] == "BUDGET_EXCEEDED"]


def test_equal_repeated_cohorts_pass_and_keep_descriptive_spread():
    result = run_comparison()
    assert result["verdict"] == "PASS" and result["exit_code"] == 0
    record = result["tasks"][0]["metrics"]["cost"]
    assert record["baseline"] == {"n": 3, "missing": 0, "median": 0.00193,
                                  "min": 0.00193, "max": 0.00193, "p25": 0.00193, "p75": 0.00193}
    assert record["change_pct"] == 0
    assert result["tasks"][0]["sample_quality"] == "repeated"


def test_percentage_budgets_use_medians_and_absolute_caps_use_worst_run():
    candidate = cohort(101, counts=(1, 1, 41))
    median_result = run_comparison(cand=candidate, policy=policy_for("cost", percent=15))
    assert median_result["verdict"] == "PASS"
    record = median_result["tasks"][0]["metrics"]["model_calls"]
    assert record["candidate"]["median"] == 1
    assert record["candidate"]["min"] == 1 and record["candidate"]["max"] == 41
    assert record["candidate"]["p25"] == 1 and record["candidate"]["p75"] == 21
    cap_result = run_comparison(cand=candidate, policy=policy_for("model_calls", cap=40))
    finding, = budget_findings(cap_result)
    assert cap_result["verdict"] == "OVER_BUDGET"
    assert finding["candidate"] == 41
    assert finding["evidence"]["statistic"] == "max"
    assert finding["evidence"]["threshold"] == 40


def test_at_limit_is_allowed_and_above_limit_blocks():
    at = run_comparison(cand=cohort(101, counts=(2, 2, 2)), policy=policy_for("model_calls", percent=100))
    over = run_comparison(cand=cohort(101, counts=(3, 3, 3)), policy=policy_for("model_calls", percent=100))
    assert at["verdict"] == "PASS"
    assert over["verdict"] == "OVER_BUDGET" and over["exit_code"] == 1


def test_single_sample_is_inconclusive_by_default_even_for_a_large_regression():
    result = run_comparison(cohort(1, counts=(1,)), cohort(101, counts=(80,)))
    assert result["verdict"] == "INCONCLUSIVE" and result["exit_code"] == 2
    assert "INSUFFICIENT_SAMPLES" in codes(result)
    assert not budget_findings(result)
    assert result["tasks"][0]["sample_quality"] == "single_sample"
    assert "MORE_MODEL_CALLS" in codes(result)


def test_explicit_single_sample_override_can_block_a_budget():
    result = run_comparison(cohort(1, counts=(1,)), cohort(101, counts=(80,)),
                            policy=policy_for("model_calls", cap=40, single=True))
    assert result["verdict"] == "OVER_BUDGET"
    assert budget_findings(result)[0]["evidence"]["sample_policy"] == "explicit_single_sample_opt_in"
    assert result["tasks"][0]["sample_quality"] == "single_sample"


def test_two_runs_do_not_satisfy_a_three_run_policy():
    result = run_comparison(cohort(1, counts=(1, 1)), cohort(101, counts=(2, 2)))
    assert result["verdict"] == "INCONCLUSIVE"
    assert result["tasks"][0]["sample_quality"] == "insufficient"


def test_unmatched_tasks_do_not_enter_matched_medians_or_budgets():
    base = dataset(*(make_trace(i, task="matched") for i in (1, 2, 3)),
                   *(make_trace(i, task="baseline-only", calls=50) for i in (11, 12, 13)))
    cand = dataset(*(make_trace(i, task="matched") for i in (101, 102, 103)),
                   *(make_trace(i, task="candidate-only", calls=90) for i in (111, 112, 113)))
    result = run_comparison(base, cand, show=True)
    assert result["verdict"] == "INCONCLUSIVE"
    assert result["summary"]["matched_tasks"] == 1
    assert result["summary"]["unmatched_baseline"] == result["summary"]["unmatched_candidate"] == 1
    matched = next(task for task in result["tasks"] if task["task"] == "matched")
    assert matched["metrics"]["model_calls"]["candidate"]["median"] == 1
    assert matched["metrics"]["cost"]["change_pct"] == 0
    assert len([f for f in result["findings"] if f["code"] == "UNMATCHED_TASK"]) == 2
    assert not budget_findings(result)
    ignored = run_comparison(base, cand, policy=policy_for("model_calls", cap=40, unmatched="ignore"))
    assert ignored["verdict"] == "PASS"


def test_no_matched_tasks_never_pass_even_when_unmatched_are_ignored():
    result = run_comparison(cohort(1, task="one"), cohort(101, task="two"),
                            policy=policy_for("model_calls", cap=40, unmatched="ignore"))
    assert result["verdict"] == "INCONCLUSIVE"
    assert {"NO_MATCHED_TASKS", "UNMATCHED_TASK"} <= codes(result)


def test_shared_run_ids_are_not_independent_repetitions():
    result = run_comparison(cohort(1), cohort(1, counts=(2, 2, 2)))
    assert result["verdict"] == "INCONCLUSIVE"
    assert "SHARED_RUN_IDS" in codes(result)
    assert not budget_findings(result)


def test_a_proven_violation_has_precedence_over_incomplete_evidence_elsewhere():
    base = dataset(*(make_trace(i, task="known") for i in (1, 2, 3)),
                   *(make_trace(i, task="unknown", model="unpriced") for i in (11, 12, 13)))
    cand = dataset(*(make_trace(i, task="known", calls=2) for i in (101, 102, 103)),
                   *(make_trace(i, task="unknown", model="unpriced") for i in (111, 112, 113)))
    result = run_comparison(base, cand)
    assert result["verdict"] == "OVER_BUDGET"
    assert result["summary"]["blocking_findings"] > 0
    assert result["summary"]["inconclusive_findings"] > 0


def test_unknown_money_is_null_and_token_only_policy_can_still_decide():
    base, cand = cohort(1, model="unpriced"), cohort(101, model="unpriced")
    cost_result = run_comparison(base, cand)
    assert cost_result["verdict"] == "INCONCLUSIVE"
    assert cost_result["tasks"][0]["metrics"]["cost"]["candidate"]["median"] is None
    token_result = run_comparison(base, cand, policy=policy_for("input_tokens", percent=15))
    assert token_result["verdict"] == "PASS"
    assert token_result["tasks"][0]["metrics"]["input_tokens"]["candidate"]["median"] == 1000


def test_partial_measurement_coverage_does_not_silently_drop_bad_samples():
    traces = [make_trace(i, calls=2) for i in (101, 102, 103)]
    attrs = dict(traces[2][1].attrs)
    del attrs["gen_ai.usage.input_tokens"]
    traces[2][1] = replace(traces[2][1], attrs=attrs)
    result = run_comparison(cand=dataset(*traces), policy=policy_for("cost", percent=15))
    assert result["verdict"] == "INCONCLUSIVE"
    stats = result["tasks"][0]["metrics"]["cost"]["candidate"]
    assert stats["n"] == 2 and stats["missing"] == 1
    assert not budget_findings(result)


@pytest.mark.parametrize("problem", ["missing_parent", "dropped", "outside", "nested_model"])
def test_structurally_partial_traces_cannot_pass_a_whole_task_budget(problem):
    traces = [make_trace(i, calls=2) for i in (101, 102, 103)]
    if problem == "missing_parent":
        traces[0][1] = replace(traces[0][1], parent_id=f"{99:016x}")
    elif problem == "dropped":
        traces[0][1] = replace(traces[0][1], dropped=True)
    elif problem == "outside":
        traces[0][1] = replace(traces[0][1], end_ns=20_000_000_000)
    else:
        traces[0][2] = replace(traces[0][2], parent_id=traces[0][1].span_id)
    result = run_comparison(cand=dataset(*traces))
    assert result["verdict"] == "INCONCLUSIVE"
    assert "DATA_INCOMPLETE" in codes(result)
    assert not budget_findings(result)


def test_missing_or_ambiguous_task_identity_is_never_inferred_from_names():
    base = cohort(1, task=None)
    result = run_comparison(base)
    assert result["verdict"] == "INCONCLUSIVE"
    assert {"DATA_INCOMPLETE", "NO_MATCHED_TASKS"} <= codes(result)
    assert result["summary"]["baseline_runs"] == 3


def test_zero_baseline_percentage_is_null_and_positive_candidate_still_blocks():
    result = run_comparison(cohort(1, output=0), cohort(101, output=1),
                            policy=policy_for("output_tokens", percent=15))
    assert result["verdict"] == "OVER_BUDGET"
    metric = result["tasks"][0]["metrics"]["output_tokens"]
    assert metric["change_kind"] == "from_zero" and metric["change_pct"] is None
    finding, = budget_findings(result)
    assert finding["change_pct"] is None
    assert finding["evidence"]["threshold"] == 0
    json.dumps(result, allow_nan=False)


def test_zero_to_zero_has_zero_change_and_passes():
    result = run_comparison(cohort(1, output=0), cohort(101, output=0),
                            policy=policy_for("output_tokens", percent=15))
    assert result["verdict"] == "PASS"
    assert result["tasks"][0]["metrics"]["output_tokens"]["change_kind"] == "equal_zero"


def test_real_measured_regression_explains_all_six_requested_sources_plus_output():
    result = run_comparison(cohort(1, tools=1),
                            cohort(101, counts=(2, 2, 2), tokens=2000, output=200,
                                   cached=0, model="large", retries=True, tools=3))
    expected = {"BUDGET_EXCEEDED", "MORE_MODEL_CALLS", "LONGER_PROMPTS", "CACHE_HIT_LOSS",
                "MORE_RETRIES", "MODEL_SWAP", "TOOL_REPETITION", "MORE_OUTPUT_TOKENS"}
    assert expected <= codes(result)
    assert result["verdict"] == "OVER_BUDGET"
    retry = next(f for f in result["findings"] if f["code"] == "MORE_RETRIES")
    assert retry["baseline"] == 0 and retry["candidate"] == 5
    cache = next(f for f in result["findings"] if f["code"] == "CACHE_HIT_LOSS")
    assert cache["evidence"]["percentage_point_change"] == -40
    assert all(not f["blocking"] for f in result["findings"] if f["code"] != "BUDGET_EXCEEDED")


def test_more_calls_do_not_automatically_claim_longer_prompts():
    result = run_comparison(cand=cohort(101, counts=(2, 2, 2)))
    assert "MORE_MODEL_CALLS" in codes(result)
    assert "LONGER_PROMPTS" not in codes(result)


def test_default_json_redacts_task_model_tool_and_arbitrary_payloads():
    secret = "private-owner-sensitive-label"
    traces = [make_trace(i, task=secret, model=secret, tools=1, tool_name=secret) for i in (1, 2, 3)]
    candidates = [make_trace(i, task=secret, model=secret + "new", tools=3, tool_name=secret) for i in (101, 102, 103)]
    for trace in traces + candidates:
        trace[1] = replace(trace[1], attrs={**trace[1].attrs,
                                          "gen_ai.input.messages": "PRIVATE_PROMPT_CONTENT",
                                          "gen_ai.tool.call.result": "PRIVATE_TOOL_RESULT"})
    result = run_comparison(dataset(*traces), dataset(*candidates),
                            policy=policy_for("model_calls", cap=40))
    encoded = json.dumps(result, allow_nan=False)
    assert secret not in encoded
    assert "PRIVATE_PROMPT_CONTENT" not in encoded and "PRIVATE_TOOL_RESULT" not in encoded
    assert result["tasks"][0]["task"].startswith("task-")
    assert all(name.startswith("model-") for name in result["tasks"][0]["models"]["baseline"])


def test_explicit_hostile_labels_remain_plain_text_in_reports():
    attack = '<img src="remote" onerror="alert(1)">\x1b[31m\n'
    result = run_comparison(cohort(1, task=attack, tools=1, tool_name=attack),
                            cohort(101, task=attack, tools=3, tool_name=attack), show=True)
    encoded = json.dumps(result, allow_nan=False)
    assert "\\u001b" not in encoded
    document = render_html(result)

    class Markup(HTMLParser):
        def __init__(self):
            super().__init__()
            self.tags = []

        def handle_starttag(self, tag, attrs):
            self.tags.append(tag)

    parser = Markup()
    parser.feed(document)
    assert "img" not in parser.tags and "script" not in parser.tags
    assert "&lt;img" in document
    assert "\x1b" not in render_terminal(result)


def test_every_declared_finding_code_is_emitted_by_real_measurements(tmp_path):
    results = [
        run_comparison(cohort(1, tools=1), cohort(101, counts=(2, 2, 2), tokens=2000,
                       output=200, cached=0, model="large", retries=True, tools=3)),
        run_comparison(cohort(1, counts=(1,), model="unpriced"), cohort(101, counts=(1,), model="unpriced")),
        run_comparison(cohort(1, task="one"), cohort(101, task="two")),
        run_comparison(cohort(1), cohort(1)),
        mix_shift_result(tmp_path),  # MIX_SHIFT needs agent transcripts, which carry the grouping labels
    ]
    actual = set().union(*(codes(result) for result in results))
    assert actual == set(FINDING_CODES)
    required = {"code", "severity", "task", "baseline", "candidate", "change_pct"}
    for result in results:
        json.dumps(result, allow_nan=False)
        for finding in result["findings"]:
            assert required <= finding.keys()
            assert finding["severity"] in {"info", "warning", "error"}
