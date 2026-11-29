# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Validate actual engine outputs and reject incompatible release-gate input."""

from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker, ValidationError
import pytest

from agentcostwitness.compare import compare
from agentcostwitness.config import load_policy, load_prices
from agentcostwitness.ingest import load_dataset
from agentcostwitness.model import ALL_METRICS, FINDING_CODES, METRICS


SCHEMA = json.loads((Path(__file__).resolve().parents[1] / "docs" / "result.schema.json").read_text(encoding="utf-8"))
VALIDATOR = Draft202012Validator(SCHEMA, format_checker=FormatChecker())


def _engine_result(tmp_path, scenario="pass"):
    def cohort(side, count, multiplier=1):
        spans = []
        for index in range(count):
            attrs = {
                "agentcostwitness.task_id": "schema-task",
                "agentcostwitness.retry": False,
                "gen_ai.operation.name": "chat",
                "gen_ai.response.model": "demo-model",
                "gen_ai.usage.input_tokens": (1000 + index) * multiplier,
                "gen_ai.usage.output_tokens": 100,
                "gen_ai.usage.cache_read.input_tokens": 500,
                "gen_ai.usage.cache_write.input_tokens": 0,
            }
            if scenario == "unmatched" and side == "candidate":
                attrs["agentcostwitness.task_id"] = "another-task"
            if scenario == "missing_identity":
                del attrs["agentcostwitness.task_id"]
            prefix = 100 if side == "baseline" or scenario == "shared_runs" else 200
            spans.append({"traceId": f"{prefix + index:032x}", "spanId": "0000000000000001",
                          "kind": 3, "startTimeUnixNano": "0", "endTimeUnixNano": "1000000",
                          "attributes": [{"key": key, "value": {"boolValue" if isinstance(value, bool)
                                         else "intValue" if isinstance(value, int) else "stringValue": value}}
                                         for key, value in attrs.items()]})
        path = tmp_path / f"{side}.json"
        path.write_bytes(json.dumps({"resourceSpans": [{"scopeSpans": [{"spans": spans}]}]}).encode())
        return load_dataset([path])

    price_path = tmp_path / "prices.yaml"
    price_path.write_bytes(b'schema_version: "1.0"\nas_of: "2026-11-17"\ncurrency: USD\nmodels:\n'
                           b'  demo-model:\n    input_per_million: 1\n    output_per_million: 2\n'
                           b'    cache_read_per_million: 0.1\n    cache_write_per_million: 1\n')
    count = 1 if scenario == "single" else 3
    return compare(cohort("baseline", count), cohort("candidate", count, 2 if scenario == "over_budget" else 1),
                   prices=None if scenario == "no_prices" else load_prices(price_path), policy=load_policy(None))


@pytest.mark.parametrize("scenario,verdict", [
    ("pass", "PASS"), ("over_budget", "OVER_BUDGET"), ("single", "INCONCLUSIVE"),
    ("unmatched", "INCONCLUSIVE"), ("no_prices", "INCONCLUSIVE"),
    ("shared_runs", "INCONCLUSIVE"), ("missing_identity", "INCONCLUSIVE"),
])
def test_real_engine_results_satisfy_schema(tmp_path, scenario, verdict):
    result = _engine_result(tmp_path, scenario)
    assert result["verdict"] == verdict
    # JSON serialization must also reject any non-finite accidental number.
    VALIDATOR.validate(json.loads(json.dumps(result, allow_nan=False)))


def test_schema_is_valid_and_matches_supported_code_and_metric_sets():
    Draft202012Validator.check_schema(SCHEMA)
    assert set(SCHEMA["$defs"]["finding"]["properties"]["code"]["enum"]) == set(FINDING_CODES)
    assert set(SCHEMA["$defs"]["metric_name"]["enum"]) == set(ALL_METRICS)
    assert set(METRICS) < set(ALL_METRICS)  # the session-start metrics are additions, the documented twelve stay


@pytest.mark.parametrize("field,value", [
    ("schema_version", "2.0"), ("tool", "some-other-tool"), ("verdict", "OK"),
    ("exit_code", 1), ("private_input", "unexpected payload"),
])
def test_gate_rejects_wrong_identity_version_verdict_or_extra_payload(tmp_path, field, value):
    result = _engine_result(tmp_path)
    result[field] = value
    with pytest.raises(ValidationError):
        VALIDATOR.validate(result)


@pytest.mark.parametrize("field", ["code", "severity", "task", "baseline", "candidate", "change_pct"])
def test_gate_contract_requires_every_minimum_finding_field(tmp_path, field):
    result = deepcopy(_engine_result(tmp_path, "over_budget"))
    del result["findings"][0][field]
    with pytest.raises(ValidationError):
        VALIDATOR.validate(result)


def test_unknown_measurements_remain_nullable_in_contract(tmp_path):
    result = _engine_result(tmp_path, "no_prices")
    assert result["prices"] is None
    assert result["tasks"][0]["metrics"]["cost"]["candidate"]["median"] is None
    VALIDATOR.validate(result)
