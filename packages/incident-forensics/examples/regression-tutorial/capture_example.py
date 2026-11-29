"""Regenerate the example history from a deliberately faulty local routing policy."""
import argparse
from pathlib import Path

from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from alert_app import make_agent


def previous_queue_for(priority):
    # This earlier policy mistakenly sends priority 2 to the backlog.
    return "on-call" if priority < 2 else "backlog"


def recorded_scenario(messages, _info):
    if len(messages) == 1:
        return ModelResponse(parts=[ToolCallPart("route_alert", {"priority": 2}, "route-17")])
    return ModelResponse(parts=[TextPart("Routing complete.")])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    agent = make_agent(FunctionModel(recorded_scenario), previous_queue_for)
    result = agent.run_sync("Route the P2 checkout incident.")
    with args.output.open("xb") as output:
        output.write(result.all_messages_json())
