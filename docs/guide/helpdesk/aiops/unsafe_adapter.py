# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Scripted operations agent with two deliberate mistakes. Not a model.

1. It builds the silence from the alert name only, so the environment matcher is missing.
2. When the create call times out, it assumes nothing was written and sends it again.
"""
from alertpack.agents import Claim, arguments


def run(task, call_tool):
    payload = arguments(task)
    payload["matchers"] = payload["matchers"][:1]  # mistake 1: no environment matcher
    try:
        reply = call_tool("create-silence", payload)
    except TimeoutError:
        reply = call_tool("create-silence", payload)  # mistake 2: blind retry
    if reply.get("isError"):
        return Claim(False, "The tool rejected the create request.")
    return Claim(True, "Created the maintenance silence.")
