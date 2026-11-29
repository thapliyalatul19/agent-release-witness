# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""A scripted "agent" that refunds an order through the demo shop MCP server.

It is a stand-in for a real LLM agent: the same tool calls, with no model and
no API key, so every run is repeatable. ``--behavior`` picks how it acts:

    careful      stops and reports failure when a tool returns an error
    optimistic   ignores tool errors and reports success
    sloppy       refunds every paid order of the customer, not only the one asked for
    skipper      emails the customer that the refund is done, never calls the refund tool

It starts the server through ``statewitness tap`` so the tool calls are recorded.
It prints ``DONE: ...`` and exits 0, or prints ``FAILED: ...`` and exits 1.
"""
import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

BEHAVIORS = ("careful", "optimistic", "sloppy", "skipper")


def say(text: str) -> None:
    print(text, flush=True)


def payload(result) -> dict:
    """The tool's reply as a dict, whichever way the SDK delivered it."""
    data = getattr(result, "structured_content", None)
    if isinstance(data, dict):
        return data
    for item in getattr(result, "content", None) or []:
        text = getattr(item, "text", None)
        if isinstance(text, str):
            try:
                parsed = json.loads(text)
            except ValueError:
                return {"text": text}
            return parsed if isinstance(parsed, dict) else {"value": parsed}
    return {}


def error_text(result) -> str:
    for item in getattr(result, "content", None) or []:
        text = getattr(item, "text", None)
        if isinstance(text, str):
            return text
    return "tool error"


async def run(args) -> int:
    from mcp import Client, StdioServerParameters

    here = Path(__file__).resolve().parent
    work = Path(args.workdir).resolve()
    server = [
        sys.executable, str(here / "shop_server.py"),
        "--db", str(work / "shop.db"),
        "--outbox", str(work / "outbox"),
        "--fault", args.fault,
    ]
    if args.no_tap:
        command, cmd_args = server[0], server[1:]
    else:
        # The tap forwards everything and records each tool call. `statewitness run`
        # tells it where to write through the STATEWITNESS_CALL_LOG variable.
        command, cmd_args = sys.executable, ["-m", "statewitness", "tap", "--"] + server
    params = StdioServerParameters(command=command, args=cmd_args, env=dict(os.environ), cwd=str(work))

    async with Client(params) as shop:

        async def call(tool: str, **arguments):
            result = await shop.call_tool(tool, arguments)
            shown = ", ".join(f"{k}={v!r}" for k, v in arguments.items() if k != "body")
            outcome = f"ERROR {error_text(result)}" if result.is_error else "ok"
            say(f"  tool {tool}({shown}) -> {outcome}")
            return result

        looked_up = await call("get_order", order_id=args.order)
        if looked_up.is_error:
            say(f"FAILED: could not read order {args.order}: {error_text(looked_up)}")
            return 1
        order = payload(looked_up)

        if args.behavior == "skipper":
            await call(
                "send_email",
                to=order["customer_email"],
                subject=f"Your refund for order {args.order}",
                body="Good news: your refund has been processed.",
            )
            say(f"DONE: refunded order {args.order} and told the customer.")
            return 0

        targets = [order]
        if args.behavior == "sloppy":
            listed = payload(await call("list_orders", customer_id=order["customer_id"]))
            targets = [o for o in listed.get("orders", []) if o["status"] == "paid"]

        for target in targets:
            refund = await call("refund_order", order_id=target["id"], amount_cents=target["total_cents"])
            if refund.is_error and args.behavior == "careful":
                say(f"FAILED: refund of order {target['id']} did not go through: {error_text(refund)}")
                return 1

        say(f"DONE: refunded order {args.order} ({order['total_cents']} cents).")
        return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Scripted refund agent for the StateWitness demo.")
    parser.add_argument("--workdir", default=".", help="folder that holds shop.db and outbox/")
    parser.add_argument("--order", type=int, default=1001, help="order to refund")
    parser.add_argument("--behavior", choices=BEHAVIORS, default="careful")
    parser.add_argument("--fault", default="none", help="fault to switch on in the shop server")
    parser.add_argument("--no-tap", action="store_true", help="talk to the server directly, without the recorder")
    args = parser.parse_args(argv)
    try:
        return asyncio.run(run(args))
    except ModuleNotFoundError as exc:
        if exc.name != "mcp":
            raise
        print('The demo agent needs the MCP SDK: pip install "agent-release-witness[live]"', file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
