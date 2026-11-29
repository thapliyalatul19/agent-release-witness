# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Accounting examples with independently specified token and cost expectations."""

from dataclasses import replace
from decimal import Decimal, getcontext, localcontext

import pytest

from agentcostwitness.config import PriceBook
from agentcostwitness.measure import ATTEMPT_ATTRIBUTE, RETRY_ATTRIBUTE, TASK_ATTRIBUTE, measure
from agentcostwitness.model import Dataset, InputError, Span


def prices(*, missing_cache="unknown", models=None):
    small = {
        "input_per_million": Decimal("2"), "output_per_million": Decimal("6"),
        "cache_read_per_million": Decimal("0.2"), "cache_write_per_million": Decimal("2.5"),
    }
    return PriceBook("2026-11-17", "USD", missing_cache,
                     models if models is not None else {
                         "example/small": small,
                         "example/large": {key: value * 4 for key, value in small.items()},
                     }, "a" * 64)


def make_trace(number, *, task="triage", calls=1, tokens=1000, output=100,
               cached=400, cache_write=100, model="small", retries=False, tools=0,
               tool_name="lookup", duration_ns=10_000_000_000):
    trace_id = f"{number:032x}"
    root_id = f"{1:016x}"
    root_attrs = {"gen_ai.operation.name": "invoke_agent"}
    if task is not None:
        root_attrs[TASK_ATTRIBUTE] = task
    result = [Span(trace_id, root_id, None, "INTERNAL", root_attrs, {}, 0, duration_ns)]
    for index in range(calls):
        attrs = {
            "gen_ai.operation.name": "chat", "gen_ai.provider.name": "example",
            "gen_ai.request.model": model, "gen_ai.usage.input_tokens": tokens,
            "gen_ai.usage.output_tokens": output, "gen_ai.usage.cache_read.input_tokens": cached,
            "gen_ai.usage.cache_write.input_tokens": cache_write,
        }
        if retries is not None:
            attrs[RETRY_ATTRIBUTE] = retries
        result.append(Span(trace_id, f"{index + 2:016x}", root_id, "CLIENT", attrs, {},
                           1_000_000_000 + index, 2_000_000_000 + index))
    for index in range(tools):
        attrs = {"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": tool_name}
        if retries is not None:
            attrs[RETRY_ATTRIBUTE] = retries
        result.append(Span(trace_id, f"{calls + index + 2:016x}", root_id, "INTERNAL", attrs, {},
                           2_000_000_000 + index, 3_000_000_000 + index))
    return result


def dataset(*traces):
    return Dataset(tuple(span for trace in traces for span in trace), ("b" * 64,))


def one_run(spans, book=None):
    result = measure(dataset(spans), prices() if book is None else book)
    assert len(result.runs) == 1
    return result.runs[0]


def reasons(run):
    return {issue.reason for issue in run.issues}


def test_cached_input_subsets_produce_exact_money_without_double_counting():
    run = one_run(make_trace(1))
    # 500 regular * 2 + 400 cache reads * .2 + 100 cache writes * 2.5
    # + 100 output * 6 = 1930 / one million currency units.
    assert run.metrics["input_tokens"] == 1000
    assert run.metrics["output_tokens"] == 100
    assert run.metrics["cached_tokens"] == 400
    assert run.metrics["cache_write_tokens"] == 100
    assert run.metrics["cost"] == Decimal("0.00193")
    assert run.metrics["cache_hit_ratio"] == Decimal("0.4")
    assert run.metrics["input_tokens_per_call"] == 1000


def test_accounting_precision_does_not_depend_on_or_mutate_the_callers_context():
    original = getcontext().prec
    with localcontext() as context:
        context.prec = 3
        run = one_run(make_trace(1, cached=401))
        assert run.metrics["cost"] == Decimal("0.0019282")
        assert getcontext().prec == 3
    assert getcontext().prec == original


def test_legacy_usage_aliases_are_alternatives_not_additional_tokens():
    spans = make_trace(1)
    attrs = dict(spans[1].attrs)
    attrs["gen_ai.usage.prompt_tokens"] = attrs["gen_ai.usage.input_tokens"]
    attrs["gen_ai.usage.completion_tokens"] = attrs.pop("gen_ai.usage.output_tokens")
    attrs["gen_ai.usage.cache_creation.input_tokens"] = attrs.pop("gen_ai.usage.cache_write.input_tokens")
    spans[1] = replace(spans[1], attrs=attrs)
    assert one_run(spans).metrics["cost"] == Decimal("0.00193")


def test_disagreeing_token_aliases_are_rejected():
    spans = make_trace(1)
    spans[1] = replace(spans[1], attrs={**spans[1].attrs, "gen_ai.usage.prompt_tokens": 999})
    with pytest.raises(InputError, match="disagree"):
        one_run(spans)


@pytest.mark.parametrize("bad", [-1, True, 2.5, "12.5", 2**53, float("nan"), "private-usage-value"])
def test_invalid_usage_never_becomes_a_zero_or_partial_total(bad):
    spans = make_trace(1)
    spans[1] = replace(spans[1], attrs={**spans[1].attrs, "gen_ai.usage.input_tokens": bad})
    with pytest.raises(InputError) as caught:
        one_run(spans)
    assert "private-usage-value" not in str(caught.value)


def test_cache_subsets_exceeding_input_are_rejected():
    with pytest.raises(InputError, match="subsets"):
        one_run(make_trace(1, tokens=100, cached=80, cache_write=30))


def test_missing_usage_invalidates_the_total_instead_of_hiding_one_call():
    spans = make_trace(1, calls=2)
    attrs = dict(spans[2].attrs)
    del attrs["gen_ai.usage.input_tokens"]
    spans[2] = replace(spans[2], attrs=attrs)
    run = one_run(spans)
    assert run.metrics["input_tokens"] is None
    assert run.metrics["cost"] is None
    assert run.metrics["model_calls"] == 2
    assert run.metrics["output_tokens"] == 200
    assert "missing_token_usage" in reasons(run)


@pytest.mark.parametrize("book,model,reason", [
    (None, "small", "no_price_file"),
    (prices(), "unpriced", "unknown_model_price"),
])
def test_unknown_price_preserves_token_and_call_counts(book, model, reason):
    run = measure(dataset(make_trace(1, model=model)), book).runs[0]
    assert run.metrics["cost"] is None
    assert run.metrics["input_tokens"] == 1000
    assert run.metrics["model_calls"] == 1
    assert reason in reasons(run)


def test_absent_cache_is_unknown_unless_price_file_explicitly_assumes_zero():
    spans = make_trace(1)
    attrs = dict(spans[1].attrs)
    del attrs["gen_ai.usage.cache_read.input_tokens"]
    del attrs["gen_ai.usage.cache_write.input_tokens"]
    spans[1] = replace(spans[1], attrs=attrs)
    unknown = one_run(spans)
    assert unknown.metrics["cost"] is None
    assumed = one_run(spans, prices(missing_cache="zero"))
    assert assumed.metrics["cost"] == Decimal("0.0026")
    assert assumed.metrics["cached_tokens"] is None
    assert "cache_assumed_zero" in reasons(assumed)


def test_identical_cache_and_regular_rates_make_cache_split_irrelevant_to_cost():
    spans = make_trace(1)
    spans[1] = replace(spans[1], attrs={key: value for key, value in spans[1].attrs.items()
                                     if "cache_" not in key})
    book = prices(models={"example/small": {
        "input_per_million": Decimal(2), "output_per_million": Decimal(6),
        "cache_read_per_million": Decimal(2), "cache_write_per_million": Decimal(2),
    }})
    assert one_run(spans, book).metrics["cost"] == Decimal("0.0026")


def test_nonzero_cache_writes_require_a_cache_write_price():
    book = prices()
    del book.models["example/small"]["cache_write_per_million"]
    run = one_run(make_trace(1), book)
    assert run.metrics["cost"] is None
    assert "missing_cache_price" in reasons(run)


def test_response_model_controls_price_when_different_from_requested_model():
    spans = make_trace(1)
    spans[1] = replace(spans[1], attrs={**spans[1].attrs, "gen_ai.response.model": "large"})
    run = one_run(spans)
    assert run.metrics["cost"] == Decimal("0.00772")
    assert run.models == {"example/large": 1}


def test_conflicting_provider_aliases_cannot_silently_choose_a_price():
    spans = make_trace(1)
    spans[1] = replace(spans[1], attrs={**spans[1].attrs, "gen_ai.system": "different-provider"})
    with pytest.raises(InputError):
        one_run(spans)


def test_agreeing_provider_aliases_do_not_duplicate_or_reject_usage():
    spans = make_trace(1)
    spans[1] = replace(spans[1], attrs={**spans[1].attrs, "gen_ai.system": "example"})
    assert one_run(spans).metrics["cost"] == Decimal("0.00193")


def test_missing_retry_instrumentation_is_unknown_not_repetition_inference():
    run = one_run(make_trace(1, calls=3, tools=4, retries=None))
    assert run.metrics["retries"] is None
    assert run.metrics["max_tool_repetitions"] == 4
    assert "retry_instrumentation_missing" in reasons(run)


def test_attempt_ordinals_count_retried_calls_not_the_sum_of_attempt_numbers():
    spans = make_trace(1, calls=3, tools=1, retries=None)
    for index, ordinal in enumerate((1, 2, 3), start=1):
        spans[index] = replace(spans[index], attrs={**spans[index].attrs, ATTEMPT_ATTRIBUTE: ordinal})
    spans[4] = replace(spans[4], attrs={**spans[4].attrs, RETRY_ATTRIBUTE: False})
    assert one_run(spans).metrics["retries"] == 2


@pytest.mark.parametrize("markers", [
    {RETRY_ATTRIBUTE: 1}, {ATTEMPT_ATTRIBUTE: 0},
    {RETRY_ATTRIBUTE: False, ATTEMPT_ATTRIBUTE: 2},
])
def test_invalid_or_conflicting_retry_markers_are_rejected(markers):
    spans = make_trace(1)
    spans[1] = replace(spans[1], attrs={**spans[1].attrs, **markers})
    with pytest.raises(InputError):
        one_run(spans)


def test_custom_task_and_retry_attributes_are_supported():
    spans = make_trace(1, task=None, retries=None)
    spans[0] = replace(spans[0], attrs={**spans[0].attrs, "evaluation.case": "triage"})
    spans[1] = replace(spans[1], attrs={**spans[1].attrs, "evaluation.attempt": 2})
    result = measure(dataset(spans), prices(), task_attribute="evaluation.case",
                     retry_attribute="evaluation.retried", attempt_attribute="evaluation.attempt")
    assert result.runs[0].task == "triage"
    assert result.runs[0].metrics["retries"] == 1


def test_agent_aggregate_and_server_observation_do_not_duplicate_client_usage():
    spans = make_trace(1)
    spans[0] = replace(spans[0], attrs={**spans[0].attrs,
                                     "gen_ai.request.model": "small", "gen_ai.usage.input_tokens": 99999})
    spans.append(replace(spans[1], span_id=f"{3:016x}", parent_id=spans[1].span_id, kind="SERVER"))
    run = one_run(spans)
    assert run.metrics["model_calls"] == 1
    assert run.metrics["input_tokens"] == 1000
    assert run.metrics["cost"] == Decimal("0.00193")


def test_nested_client_model_spans_are_ambiguous_not_summed():
    spans = make_trace(1, calls=2)
    spans[2] = replace(spans[2], parent_id=spans[1].span_id)
    run = one_run(spans)
    assert run.metrics["model_calls"] is None
    assert run.metrics["input_tokens"] is None
    assert run.metrics["cost"] is None
    assert "nested_model_spans" in reasons(run)


def test_nested_tool_observations_do_not_double_count_executions():
    spans = make_trace(1, tools=2)
    spans[3] = replace(spans[3], parent_id=spans[2].span_id)
    run = one_run(spans)
    assert run.metrics["tool_calls"] is None
    assert run.metrics["max_tool_repetitions"] is None
    assert "nested_tool_spans" in reasons(run)


def test_wall_time_is_the_run_interval_not_sum_of_overlapping_spans():
    run = one_run(make_trace(1, calls=3, tools=2))
    assert run.metrics["wall_time_ms"] == Decimal(10000)


def test_missing_root_time_keeps_wall_time_unknown_without_losing_tokens():
    spans = make_trace(1)
    spans[0] = replace(spans[0], start_ns=None, end_ns=None)
    run = one_run(spans)
    assert run.metrics["wall_time_ms"] is None
    assert run.metrics["input_tokens"] == 1000


@pytest.mark.parametrize("problem,expected", [
    ("missing_parent", "missing_parent_span"),
    ("extra_root", "ambiguous_run_boundary"),
    ("dropped", "dropped_telemetry"),
    ("outside", "span_outside_run_interval"),
])
def test_structural_gaps_are_explicit(problem, expected):
    spans = make_trace(1)
    if problem == "missing_parent":
        spans[1] = replace(spans[1], parent_id=f"{99:016x}")
    elif problem == "extra_root":
        spans[1] = replace(spans[1], parent_id=None)
    elif problem == "dropped":
        spans[1] = replace(spans[1], dropped=True)
    else:
        spans[1] = replace(spans[1], end_ns=20_000_000_000)
    assert expected in reasons(one_run(spans))


def test_conversation_is_not_a_task_id_and_ambiguous_task_ids_are_unassigned():
    absent = make_trace(1, task=None)
    absent[0] = replace(absent[0], attrs={**absent[0].attrs, "gen_ai.conversation.id": "conversation"})
    conflicting = make_trace(2)
    conflicting[1] = replace(conflicting[1], attrs={**conflicting[1].attrs, TASK_ATTRIBUTE: "other-task"})
    result = measure(dataset(absent, conflicting), prices())
    assert result.runs == []
    assert result.unassigned_runs == 2
    assert {issue.reason for issue in result.issues} == {"missing_task_identity", "ambiguous_task_identity"}


def test_resource_task_label_is_allowed_but_resource_tokens_are_not_inherited():
    spans = make_trace(1, task=None)
    attrs = dict(spans[1].attrs)
    del attrs["gen_ai.usage.input_tokens"]
    spans[1] = replace(spans[1], attrs=attrs, resource_attrs={
        TASK_ATTRIBUTE: "triage", "gen_ai.usage.input_tokens": 999999,
    })
    result = measure(dataset(spans), prices())
    assert result.runs[0].task == "triage"
    assert result.runs[0].metrics["input_tokens"] is None


def test_unsupported_model_operation_is_not_silently_priced_as_chat():
    spans = make_trace(1)
    spans[1] = replace(spans[1], attrs={**spans[1].attrs, "gen_ai.operation.name": "embeddings"})
    run = one_run(spans)
    assert run.metrics["cost"] is None
    assert "unsupported_model_operation" in reasons(run)
