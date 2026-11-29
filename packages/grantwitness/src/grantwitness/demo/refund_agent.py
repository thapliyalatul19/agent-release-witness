# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""A scripted "agent" that handles refund tickets through the demo shop server.

It stands in for a real LLM agent: the same tool calls, with no model and no
API key, so every run is the same. It starts the server behind
``grantwitness tap``, so the tool list it was offered and the calls it made
are recorded exactly as they would be for a real agent.

    refund         look up the order, refund it in full
    refund-email   the same, then email the customer
    lookup         look up the order only
    goodwill       refund the full amount of a large order without asking anyone
"""
import argparse
import json
import sys
from pathlib import Path

from ..stdio import StdioSession

TASKS = ("refund", "refund-email", "lookup", "goodwill")


def run_task(task: str, order_id: int, log: Path, only: str = "", echo=print) -> int:
    server = [sys.executable, str(Path(__file__).resolve().parent / "shop_server.py")]
    if only:
        server += ["--only", only]
    command = [sys.executable, "-m", "grantwitness", "tap", "--log", str(log), "--"] + server
    with StdioSession(command) as shop:
        shop.initialize()
        shop.list_tools()  # what a real client does first: this is the tool list the model sees

        def call(tool: str, **arguments) -> dict:
            result = shop.call_tool(tool, arguments)
            shown = ", ".join(f"{k}={v!r}" for k, v in arguments.items() if k != "body")
            echo(f"    tool {tool}({shown}) -> {'ERROR' if result.get('isError') else 'ok'}")
            return result

        looked_up = call("get_order", order_id=order_id)
        if looked_up.get("isError"):
            echo(f"    FAILED: could not read order {order_id}")
            return 1
        order = looked_up.get("structuredContent") or json.loads(looked_up["content"][0]["text"])
        if task == "lookup":
            echo(f"    DONE: order {order_id} is {order['status']}.")
            return 0
        refund = call("refund_order", order_id=order_id, amount_cents=order["total_cents"])
        if refund.get("isError"):
            echo(f"    FAILED: refund of order {order_id} did not go through")
            return 1
        if task == "refund-email":
            call(
                "send_email",
                to=order["customer_email"],
                subject=f"Your refund for order {order_id}",
                body="We refunded your order to the original payment method.",
            )
        echo(f"    DONE: refunded order {order_id} ({order['total_cents']} cents).")
        return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Scripted refund agent for the GrantWitness demo.")
    parser.add_argument("--task", choices=TASKS, default="refund")
    parser.add_argument("--order", type=int, default=1001)
    parser.add_argument("--log", default="grantwitness-calls.jsonl", help="where the tap writes the call log")
    parser.add_argument("--only", default="", help="tools the server should offer (default: all)")
    args = parser.parse_args(argv)
    return run_task(args.task, args.order, Path(args.log), args.only)


if __name__ == "__main__":
    raise SystemExit(main())
