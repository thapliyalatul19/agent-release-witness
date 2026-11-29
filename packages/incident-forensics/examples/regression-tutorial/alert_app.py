"""Example application and test adapter for an incident routing tool."""
from pydantic_ai import Agent
from pydantic_ai.messages import ToolReturnPart


def queue_for(priority: int) -> str:
    return "on-call" if priority <= 2 else "backlog"


def make_agent(model, queue=queue_for):
    agent = Agent(model)

    @agent.tool_plain
    def route_alert(priority: int) -> str:
        """Choose the queue for an incident priority from 1 to 5."""
        return queue(priority)

    return agent


def run_case(model, prompt):
    """Use the real routing function. Its dependencies are local to this example."""
    return make_agent(model).run_sync(prompt)


def assert_p2_pages_on_call(result, requests):
    """Check the decision made by today's tool on this run."""
    replies = [
        part.content
        for part in requests[-1][-1].parts
        if isinstance(part, ToolReturnPart) and part.tool_name == "route_alert"
    ]
    assert replies == ["on-call"], f"P2 must page on-call, got {replies!r}"
