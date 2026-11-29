"""Application entry point and expected behavior for pydantic-ai issue 161."""

from pydantic import BaseModel
from pydantic_ai import Agent


class Location(BaseModel):
    city: str
    country: str


async def run_case(model, prompt):
    """Run the real historical framework with a local scripted model."""
    return await Agent(model, result_type=Location).run(prompt)


def assert_case(result, requests):
    """The SDK must account for every tool ID before reuse of the history."""
    history = result.all_messages() if result is not None else requests[-1]
    response_index = next(
        index for index, message in enumerate(history)
        if message.role == "model-structured-response"
    )
    calls = history[response_index].calls
    expected = [call.tool_call_id for call in calls]
    assert len(expected) == 2 and len(set(expected)) == 2, "Expected two distinct tool calls"

    replies = [
        message.tool_call_id for message in history[response_index + 1:]
        if message.role in {"tool-return", "retry-prompt"}
    ]
    missing = [call_id for call_id in expected if call_id not in replies]
    assert not missing, f"Missing tool replies: {missing}"
    assert sorted(replies) == sorted(expected), "Unexpected or duplicate tool replies"
