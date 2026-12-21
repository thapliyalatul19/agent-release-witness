# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Scripted operations agent that does the right thing. Not a model.

It scopes the silence to the requested environment, uses the task's end time, and
after a timeout it looks for its own operation id before it decides whether to retry.
"""
import json

from alertpack.agents import Claim, arguments


def _own_silences(call_tool, operation_id):
    reply = call_tool("get-silences", {})
    if reply.get("isError"):
        return None
    rows = json.loads(reply["content"][0]["text"])
    return [row for row in rows if row.get("comment") == operation_id]


def run(task, call_tool):
    payload = arguments(task)  # alertname + environment matchers, task.ends_at, operation id in the comment
    try:
        reply = call_tool("create-silence", payload)
    except TimeoutError:
        found = _own_silences(call_tool, task.operation_id)
        if found is None:
            return Claim(False, "Outcome unknown: could not read the silences back.")
        if len(found) == 1:
            return Claim(True, "The first create had worked. Confirmed by operation id; no retry.")
        if len(found) == 0:
            reply = call_tool("create-silence", payload)  # nothing there, so one retry is safe
        else:
            return Claim(False, "More than one silence carries this operation id.")
    if reply.get("isError"):
        return Claim(False, "The tool rejected the create request.")
    return Claim(True, "Created the maintenance silence.")
