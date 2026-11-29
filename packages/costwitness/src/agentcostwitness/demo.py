# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Deterministic scripted traces: unchanged task outcomes, different resource use."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from .artifacts import write_reports
from .compare import compare
from .config import load_policy, load_prices
from .ingest import load_dataset
from .model import InputError

PRICE_YAML = '''# Fictional demonstration rates, not any provider's advertised prices.
schema_version: "1.0"
as_of: "2026-11-17"
currency: USD
missing_cache: unknown
description: Synthetic fixed text-token prices for the offline demo only.
models:
  demo/demo-small:
    input_per_million: 2.00
    output_per_million: 8.00
    cache_read_per_million: 0.20
    cache_write_per_million: 2.50
'''

POLICY_YAML = '''schema_version: "1.0"
minimum_samples: 3
allow_single_sample: false
unmatched_tasks: inconclusive
limits:
  cost:
    max_increase_pct: 15
  model_calls:
    max: 40
'''


def _id(value: str, length: int) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:length]


def _attrs(values: dict[str, Any]) -> list[dict[str, Any]]:
    result = []
    for key, value in values.items():
        kind = "boolValue" if isinstance(value, bool) else "intValue" if isinstance(value, int) else "stringValue"
        result.append({"key": key, "value": {kind: str(value) if kind == "intValue" else value}})
    return result


def _trace(scenario: str, task: str, repetition: int, *, regression: bool) -> list[dict[str, Any]]:
    label = f"{scenario}/{task}/{repetition}"
    trace = _id(label, 32)
    root = _id(label + "/root", 16)
    begin = 1_800_000_000_000_000_000 + repetition * 60_000_000_000
    summarize = task == "summarize-incident"
    calls = 2 if summarize else 7 if regression else 3
    tools = 1 if summarize else 6 if regression else 2
    duration = (8 if summarize else 22 if regression else 8) * 1_000_000_000
    root_span = {"traceId": trace, "spanId": root, "name": "scripted task", "kind": 1,
                 "startTimeUnixNano": str(begin), "endTimeUnixNano": str(begin + duration),
                 "attributes": _attrs({"agentcostwitness.task_id": task, "gen_ai.operation.name": "invoke_agent",
                                       "demo.result": "incident summarized" if summarize else "ticket created"}),
                 "status": {"code": 1}}
    spans = [root_span]
    for index in range(calls):
        inp = (20000 if summarize else 1200) + (repetition - 2) * (1000 if summarize else 60)
        out = (100 if summarize else 80) + (repetition - 2) * (5 if summarize else 4)
        cache = inp * 9 // 10 if summarize and not regression else 0
        offset = 100_000_000 + index * 800_000_000
        spans.append({"traceId": trace, "spanId": _id(label + f"/model/{index}", 16), "parentSpanId": root,
                      "name": "chat demo-small", "kind": 3, "startTimeUnixNano": str(begin + offset),
                      "endTimeUnixNano": str(begin + offset + 500_000_000), "status": {"code": 1},
                      "attributes": _attrs({"gen_ai.operation.name": "chat", "gen_ai.provider.name": "demo",
                                            "gen_ai.request.model": "demo-small", "gen_ai.response.model": "demo-small",
                                            "gen_ai.usage.input_tokens": inp, "gen_ai.usage.output_tokens": out,
                                            "gen_ai.usage.cache_read.input_tokens": cache,
                                            "gen_ai.usage.cache_write.input_tokens": 0,
                                            "agentcostwitness.retry": not summarize and index >= 3})})
    for index in range(tools):
        offset = 600_000_000 + index * 800_000_000
        spans.append({"traceId": trace, "spanId": _id(label + f"/tool/{index}", 16), "parentSpanId": root,
                      "name": "fetch context", "kind": 1, "startTimeUnixNano": str(begin + offset),
                      "endTimeUnixNano": str(begin + offset + 150_000_000), "status": {"code": 1},
                      "attributes": _attrs({"gen_ai.operation.name": "execute_tool",
                                            "gen_ai.tool.name": "fetch-incident" if summarize else "lookup-routing",
                                            "agentcostwitness.retry": not summarize and index >= 2})})
    return spans


def _document(scenario: str, *, regression: bool, single: bool = False) -> dict[str, Any]:
    spans = []
    for task in ("summarize-incident", "route-ticket"):
        for repetition in ([2] if single else range(5)):
            spans.extend(_trace(scenario, task, repetition, regression=regression))
    return {"resourceSpans": [{"resource": {"attributes": _attrs({"service.name": "agentcostwitness-offline-demo"})},
                                "scopeSpans": [{"scope": {"name": "scripted-fixture", "version": "1"}, "spans": spans}]}]}


def _outcomes(document: dict[str, Any]) -> dict[str, set[str]]:
    outcomes: dict[str, set[str]] = {}
    for span in document["resourceSpans"][0]["scopeSpans"][0]["spans"]:
        attrs = {item["key"]: next(iter(item["value"].values())) for item in span["attributes"]}
        if "agentcostwitness.task_id" in attrs:
            outcomes.setdefault(attrs["agentcostwitness.task_id"], set()).add(attrs["demo.result"])
    return outcomes


def run_demo(out: Path, *, show_labels: bool = False) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    try:
        if out.exists() and any(out.iterdir()):
            raise InputError("Demo output directory must be new or empty.")
        inputs = out / "inputs"
        inputs.mkdir(parents=True, exist_ok=True)
        (out / "prices.yaml").write_bytes(PRICE_YAML.encode())
        (out / "policy.yaml").write_bytes(POLICY_YAML.encode())
        docs = {
            "baseline": _document("baseline", regression=False),
            "clean": _document("clean", regression=False),
            "regressed": _document("regressed", regression=True),
            "single-baseline": _document("single-baseline", regression=False, single=True),
            "single-candidate": _document("single-candidate", regression=True, single=True),
        }
        for name, document in docs.items():
            (inputs / f"{name}.json").write_bytes((json.dumps(document, indent=2) + "\n").encode())
        prices, policy = load_prices(out / "prices.yaml"), load_policy(out / "policy.yaml")
        cases = (("clean", "baseline", "clean", "PASS"),
                 ("regressed", "baseline", "regressed", "OVER_BUDGET"),
                 ("single", "single-baseline", "single-candidate", "INCONCLUSIVE"))
        summaries, regressed = [], {}
        for name, base, cand, expected in cases:
            functional_pass = _outcomes(docs[base]) == _outcomes(docs[cand])
            result = compare(load_dataset([inputs / f"{base}.json"]), load_dataset([inputs / f"{cand}.json"]),
                             prices=prices, policy=policy, show_labels=show_labels)
            write_reports(result, out / name)
            summaries.append({"case": name, "functional_assertions_passed": functional_pass,
                              "expected_verdict": expected, "actual_verdict": result["verdict"],
                              "comparison_exit_code": result["exit_code"]})
            if name == "regressed":
                regressed = result
        success = all(case["functional_assertions_passed"] and case["expected_verdict"] == case["actual_verdict"] for case in summaries)
        summary = {"demo_kind": "scripted_offline_fixture", "real_provider_calls": 0,
                   "calibration_passed": success, "cases": summaries}
        (out / "demo-summary.json").write_bytes((json.dumps(summary, indent=2) + "\n").encode())
        if not success:
            raise InputError("Demo calibration failed; inspect its generated result files.")
        return summaries, regressed
    except OSError:
        raise InputError("Cannot create demo files in the requested output directory.") from None

