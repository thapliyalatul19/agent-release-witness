# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Synthetic agent traces written by hand, in the same shape as the real files.

Nothing here comes from a real session: ids, names, prompts and paths are made up.
"""
import json

SESSION = "11111111-2222-3333-4444-555555555555"


def stamp(seconds):
    whole = int(seconds)
    millis = int(round((seconds - whole) * 1000))
    return f"2026-01-01T10:{whole // 60:02d}:{whole % 60:02d}.{millis:03d}Z"


def usage(inp, create, read, out, thinking=None, iterations=None):
    block = {"input_tokens": inp, "cache_creation_input_tokens": create,
             "cache_read_input_tokens": read, "output_tokens": out}
    if thinking is not None:
        block["output_tokens_details"] = {"thinking_tokens": thinking}
    if iterations is not None:
        block["iterations"] = iterations
    return block


def user_prompt(uuid, ts, text="synthetic task text", sidechain=False, agent=None, session=SESSION):
    record = {"parentUuid": None, "isSidechain": sidechain, "type": "user", "uuid": uuid,
              "timestamp": stamp(ts), "sessionId": session, "version": "2.1.295",
              "message": {"role": "user", "content": text}}
    if agent:
        record["agentId"] = agent
    return record


def assistant(uuid, parent, mid, ts, content, use, model="synthetic-model-a", sidechain=False,
              agent=None, session=SESSION, extra=None):
    record = {"parentUuid": parent, "isSidechain": sidechain, "type": "assistant", "uuid": uuid,
              "timestamp": stamp(ts), "sessionId": session, "version": "2.1.295",
              "message": {"id": mid, "model": model, "role": "assistant", "content": content}}
    if use is not None:
        record["message"]["usage"] = use
    if agent:
        record["agentId"] = agent
    record.update(extra or {})
    return record


def tool_use(tool_id, name="Bash"):
    return {"type": "tool_use", "id": tool_id, "name": name, "input": {"command": "synthetic"}}


def tool_result(uuid, parent, ts, tool_id, error=None, sidechain=False, agent=None, session=SESSION):
    block = {"type": "tool_result", "tool_use_id": tool_id, "content": "synthetic output"}
    if error is not None:
        block["is_error"] = error
    record = {"parentUuid": parent, "isSidechain": sidechain, "type": "user", "uuid": uuid,
              "timestamp": stamp(ts), "sessionId": session, "version": "2.1.295",
              "message": {"role": "user", "content": [block]}}
    if agent:
        record["agentId"] = agent
    return record


def write_jsonl(path, records, trailer=""):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r) for r in records) + "\n" + trailer, encoding="utf-8")


def session_records(session=SESSION, scale=1):
    """A session with a streamed message, a failed tool then a retry, an advisor call and an API error."""
    u1 = usage(2 * scale, 100, 1000 * scale, 50, thinking=10)
    advisor = [{"type": "message", "input_tokens": 2, "output_tokens": 5, "cache_read_input_tokens": 10,
                "cache_creation_input_tokens": 0},
               {"type": "advisor_message", "model": "synthetic-advisor", "input_tokens": 4000,
                "output_tokens": 300, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}]
    return [
        {"type": "queue-operation", "operation": "enqueue", "timestamp": stamp(0), "sessionId": session},
        user_prompt("u1", 1, session=session),
        # one streamed message written as two lines with the same id and the same usage
        assistant("a1", "u1", "msg_1", 2, [{"type": "thinking", "thinking": ""}], u1, session=session),
        assistant("a2", "a1", "msg_1", 2.5, [tool_use("tool_1")], u1, session=session),
        tool_result("u2", "a2", 4, "tool_1", error=False, session=session),
        assistant("a3", "u2", "msg_2", 5, [tool_use("tool_2")], usage(3, 0, 1200, 20), session=session),
        tool_result("u3", "a3", 6, "tool_2", error=True, session=session),
        assistant("a4", "u3", "msg_3", 7, [tool_use("tool_3")], usage(3, 0, 1300, 25), session=session),
        tool_result("u4", "a4", 9, "tool_3", error=False, session=session),
        assistant("a5", "u4", "msg_4", 10, [{"type": "text", "text": "done"}],
                  usage(3, 50, 1400, 30, iterations=advisor), session=session),
        assistant("a6", "a5", "msg_err", 11, [{"type": "text", "text": "limit"}], usage(0, 0, 0, 0),
                  model="<synthetic>", session=session, extra={"isApiErrorMessage": True}),
    ]


def subagent_records(session=SESSION, agent="agentA1"):
    return [
        user_prompt("s-u1", 3, sidechain=True, agent=agent, session=session),
        assistant("s-a1", "s-u1", "msg_sub1", 3.5, [tool_use("tool_sub1", "Read")], usage(7, 0, 500, 40),
                  model="synthetic-model-b", sidechain=True, agent=agent, session=session),
        tool_result("s-u2", "s-a1", 3.9, "tool_sub1", sidechain=True, agent=agent, session=session),
    ]


def write_session(directory, session=SESSION, scale=1, subagents=True):
    """Write ``<session>.jsonl`` and, if asked, its sub-agent files. Returns the session path."""
    main = directory / f"{session}.jsonl"
    write_jsonl(main, session_records(session, scale))
    if subagents:
        write_jsonl(directory / session / "subagents" / "agent-A1.jsonl", subagent_records(session))
        (directory / session / "subagents" / "agent-A1.meta.json").write_text(
            json.dumps({"agentType": "worker"}), encoding="utf-8")
    return main


def attr(key, value):
    if isinstance(value, bool):
        return {"key": key, "value": {"boolValue": value}}
    if isinstance(value, int):
        return {"key": key, "value": {"intValue": str(value)}}
    return {"key": key, "value": {"stringValue": value}}


def otel_span(span_id, name, start, end, attrs=(), parent=None, trace="a" * 32):
    span = {"traceId": trace, "spanId": span_id, "name": name, "kind": 1,
            "startTimeUnixNano": str(int(start * 1e9)), "endTimeUnixNano": str(int(end * 1e9)),
            "attributes": [attr(k, v) for k, v in attrs]}
    if parent:
        span["parentSpanId"] = parent
    return span


def otel_batch(spans, version="2.1.295"):
    return {"resourceSpans": [{
        "resource": {"attributes": [attr("service.name", "claude-code"), attr("service.version", version),
                                    attr("user.email", "synthetic-account")]},
        "scopeSpans": [{"scope": {"name": "claude-code"}, "spans": spans}]}]}


def otel_lines(trace="a" * 32):
    spans = [
        otel_span("0000000000000001", "claude_code.interaction", 100, 120, trace=trace),
        otel_span("0000000000000002", "claude_code.llm_request", 101, 103, parent="0000000000000001", trace=trace,
                  attrs=[("model", "synthetic-model-a"), ("input_tokens", 5), ("output_tokens", 40),
                         ("cache_read_tokens", 900), ("cache_creation_tokens", 80), ("attempt", 1),
                         ("success", True)]),
        otel_span("0000000000000003", "claude_code.tool", 104, 106, parent="0000000000000001", trace=trace,
                  attrs=[("tool_name", "Bash")]),
        otel_span("0000000000000004", "claude_code.tool.execution", 104.5, 105.5, parent="0000000000000003",
                  trace=trace, attrs=[("success", False)]),
        otel_span("0000000000000005", "claude_code.tool", 107, 108, parent="0000000000000001", trace=trace,
                  attrs=[("tool_name", "Bash")]),
        otel_span("0000000000000006", "claude_code.tool.execution", 107, 108, parent="0000000000000005",
                  trace=trace, attrs=[("success", True)]),
        otel_span("0000000000000007", "claude_code.llm_request", 109, 112, parent="0000000000000001", trace=trace,
                  attrs=[("model", "synthetic-model-a"), ("input_tokens", 6), ("output_tokens", 60),
                         ("cache_read_tokens", 1000), ("cache_creation_tokens", 0), ("attempt", 2)]),
    ]
    side = [otel_span("00000000000000f1", "claude_code.llm_request", 50, 51, trace="b" * 32,
                      attrs=[("model", "synthetic-model-a"), ("input_tokens", 1), ("output_tokens", 1)])]
    return [json.dumps(otel_batch(spans)), json.dumps(otel_batch(side)),
            json.dumps(otel_batch(spans))]  # a replayed batch


def codex_records(version="0.167.0-alpha.3.2"):
    def stamp_at(n):
        return f"2026-01-01T11:00:{n:02d}.000Z"

    def usage_record(n, rid, inp, cached, out, reasoning):
        use = {"input_tokens": inp, "cached_input_tokens": cached, "cache_write_input_tokens": 0,
               "output_tokens": out, "reasoning_output_tokens": reasoning, "total_tokens": inp + out}
        return {"timestamp": stamp_at(n), "type": "token_usage_record",
                "payload": {"response_id": rid, "usage": use, "turn_token_usage": use,
                            "thread_token_usage": use}}
    return [
        {"timestamp": stamp_at(0), "type": "session_meta",
         "payload": {"id": "codex-synthetic-1", "cli_version": version, "originator": "codex_exec"}},
        {"timestamp": stamp_at(1), "type": "turn_context", "payload": {"model": "synthetic-model-c"}},
        {"timestamp": stamp_at(2), "type": "response_item",
         "payload": {"type": "custom_tool_call", "call_id": "call_1", "name": "exec", "input": "synthetic"}},
        usage_record(3, "resp_1", 1000, 0, 100, 40),
        {"timestamp": stamp_at(5), "type": "response_item",
         "payload": {"type": "custom_tool_call_output", "call_id": "call_1", "output": []}},
        {"timestamp": stamp_at(6), "type": "response_item",
         "payload": {"type": "function_call", "call_id": "call_2", "name": "read_file", "arguments": "{}"}},
        usage_record(8, "resp_2", 1500, 1000, 120, 0),
        {"timestamp": stamp_at(9), "type": "response_item",
         "payload": {"type": "function_call_output", "call_id": "call_2", "output": "x"}},
    ]
