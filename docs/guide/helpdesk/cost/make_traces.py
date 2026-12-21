# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Write synthetic OpenTelemetry trace files for the cost example.

Everything here is made up: no model was called and nothing was measured on a
real system. The seed is fixed, so every run writes the same bytes.

    python make_traces.py            # writes traces/*.json
"""
import json
import random
from pathlib import Path

SEED = 20261221
RUNS = 8          # independent runs per task and side
FEW = 2           # runs per task in the "too few samples" file
OUT = Path(__file__).parent / "traces"
CACHED_PROMPT = 1800   # tokens of the system prompt that can be cached

# Per task and version: (number of model calls, input tokens per call, cache-read
# tokens per call, output tokens per call, tools called in order).
SHAPES = {
    "open-ticket": {
        "baseline": (3, 2300, CACHED_PROMPT, 90,
                     ["create_ticket", "get_ticket"]),
        # v2: also searches the knowledge base and looks for an existing ticket
        "candidate": (5, 3000, CACHED_PROMPT, 100,
                      ["search_knowledge", "get_ticket", "create_ticket", "get_ticket"]),
        # repaired: same checks, issued in the first turn, and only
        # short excerpts go back into the prompt
        "repaired": (3, 2400, CACHED_PROMPT, 95,
                     ["search_knowledge", "get_ticket", "create_ticket", "get_ticket"]),
    },
    "check-ticket": {
        "baseline": (2, 2000, CACHED_PROMPT, 70, ["get_ticket"]),
        # v2: the new instruction sits in front of the cached part, so no reuse
        "candidate": (2, 2000, 0, 70, ["get_ticket"]),
        "repaired": (2, 2000, CACHED_PROMPT, 70, ["get_ticket"]),
    },
}


def attr(key, value):
    if isinstance(value, bool):
        return {"key": key, "value": {"boolValue": value}}
    if isinstance(value, int):
        return {"key": key, "value": {"intValue": str(value)}}
    return {"key": key, "value": {"stringValue": value}}


def hex_id(rng, nbytes):
    return "".join(rng.choice("0123456789abcdef") for _ in range(nbytes * 2))


def one_run(rng, task, shape, clock, extra_call):
    calls, inp, cached, out, tools = shape
    if extra_call:
        calls += 1
    trace_id = hex_id(rng, 16)
    root_id = hex_id(rng, 8)
    spans = []
    t = clock
    ms = 1_000_000
    for i in range(calls):
        jitter = rng.uniform(0.96, 1.04)
        call_in = int(inp * jitter)
        call_out = int(out * rng.uniform(0.9, 1.1))
        spans.append({
            "traceId": trace_id, "spanId": hex_id(rng, 8), "parentSpanId": root_id,
            "name": "chat model-s", "kind": 3,
            "startTimeUnixNano": str(t), "endTimeUnixNano": str(t + 700 * ms),
            "status": {"code": 1},
            "attributes": [
                attr("gen_ai.operation.name", "chat"),
                attr("gen_ai.provider.name", "helpdesk-demo"),
                attr("gen_ai.request.model", "model-s"),
                attr("gen_ai.response.model", "model-s"),
                attr("gen_ai.usage.input_tokens", call_in),
                attr("gen_ai.usage.output_tokens", call_out),
                attr("gen_ai.usage.cache_read.input_tokens", cached),
                attr("gen_ai.usage.cache_write.input_tokens", 0),
                attr("agentcostwitness.retry", False),
            ],
        })
        t += 800 * ms
        # tools beyond one per model call are issued in the first turn
        extra_tools = max(0, len(tools) - calls)
        if i == 0:
            todo = tools[:1 + extra_tools]
        elif i + extra_tools < len(tools):
            todo = [tools[i + extra_tools]]
        else:
            todo = []
        for tool in todo:
            spans.append({
                "traceId": trace_id, "spanId": hex_id(rng, 8), "parentSpanId": root_id,
                "name": "tool " + tool, "kind": 1,
                "startTimeUnixNano": str(t), "endTimeUnixNano": str(t + 300 * ms),
                "status": {"code": 1},
                "attributes": [
                    attr("gen_ai.operation.name", "execute_tool"),
                    attr("gen_ai.tool.name", tool),
                    attr("agentcostwitness.retry", False),
                ],
            })
            t += 400 * ms
    spans.insert(0, {
        "traceId": trace_id, "spanId": root_id, "name": "help-desk task", "kind": 1,
        "startTimeUnixNano": str(clock), "endTimeUnixNano": str(t),
        "status": {"code": 1},
        "attributes": [
            attr("agentcostwitness.task_id", task),
            attr("gen_ai.operation.name", "invoke_agent"),
        ],
    })
    return spans, t + 1000 * ms


def document(spans):
    return {"resourceSpans": [{
        "resource": {"attributes": [attr("service.name", "helpdesk-assistant-synthetic")]},
        "scopeSpans": [{"scope": {"name": "synthetic-generator", "version": "1"},
                        "spans": spans}],
    }]}


def build(version, rng, runs, long_candidate_run=False):
    spans = []
    clock = 1_800_000_000_000_000_000
    for task, shapes in SHAPES.items():
        for n in range(runs):
            # one slow run in the v2 open-ticket sample makes a 6th model call
            extra = long_candidate_run and task == "open-ticket" and n == 5
            s, clock = one_run(rng, task, shapes[version], clock, extra)
            spans.extend(s)
    return document(spans)


def main():
    OUT.mkdir(exist_ok=True)
    rng = random.Random(SEED)
    files = {
        "baseline.json": build("baseline", rng, RUNS),
        "candidate.json": build("candidate", rng, RUNS, long_candidate_run=True),
        "repaired.json": build("repaired", rng, RUNS),
        "candidate-few.json": build("candidate", rng, FEW),
    }
    for name, doc in files.items():
        (OUT / name).write_text(json.dumps(doc, separators=(",", ":")) + "\n", encoding="utf-8")
        print("wrote", OUT / name)


if __name__ == "__main__":
    main()
