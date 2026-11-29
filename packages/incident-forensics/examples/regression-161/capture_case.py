"""Recreate the failed run from the two tool calls in Pydantic AI issue 161.

This script is run against the pre-fix revision by verify.py. The model reply
is reconstructed from the public reproducer. Subsequent behavior comes from
the installed historical framework.
"""

import asyncio
import json
import sys
from pathlib import Path

from pydantic_ai.messages import MessagesTypeAdapter, ModelStructuredResponse, ToolCall
from pydantic_ai.models.function import FunctionModel

from issue161_case import run_case


class EndOfCapture(Exception):
    pass


async def capture():
    recorded = None

    async def model_reply(messages, info):
        nonlocal recorded
        if recorded is None and not any(m.role == "model-structured-response" for m in messages):
            return ModelStructuredResponse(calls=[
                ToolCall.from_json(
                    "final_result", '{"city:":"test city","country":"test country"}', "call_1"
                ),
                ToolCall.from_json(
                    "final_result", '{"city":"test city 2","country":"test country 2"}', "call_2"
                ),
            ])

        # Record the actual framework-produced messages at the provider boundary.
        # Stop before an external provider would reject the request with HTTP 400.
        recorded = json.loads(MessagesTypeAdapter.dump_json(messages))
        raise EndOfCapture

    try:
        await run_case(FunctionModel(model_reply), "Generate a search query")
    except EndOfCapture:
        return recorded
    raise RuntimeError("Expected to reach the incomplete retry request on the pre-fix revision")


if __name__ == "__main__":
    Path(sys.argv[1]).write_text(json.dumps(asyncio.run(capture()), indent=2) + "\n", encoding="utf-8")
