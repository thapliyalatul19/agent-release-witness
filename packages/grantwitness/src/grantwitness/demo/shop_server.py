# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""A small MCP server for a shop, over stdio. Part of the GrantWitness demo.

    python shop_server.py                  offers all six tools
    python shop_server.py --only a,b,c     offers only the named tools

It speaks the MCP stdio transport directly (JSON-RPC, one message per line)
and needs nothing beyond the Python standard library. Orders live in memory,
so every start is a fresh shop. Four tools are what a refund agent needs. Two
are there because the server was built for every team at once:
``delete_customer`` and ``export_all_orders``.
"""
import argparse
import json
import sys

VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")


def _schema(**props):
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


INT, STR = {"type": "integer"}, {"type": "string"}

TOOLS = [
    {
        "name": "get_order",
        "description": "Look up one order, with the customer's name and email.",
        "inputSchema": _schema(order_id=INT),
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "list_orders",
        "description": "List every order of one customer.",
        "inputSchema": _schema(customer_id=INT),
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "refund_order",
        "description": "Refund an order and mark it refunded.",
        "inputSchema": _schema(order_id=INT, amount_cents=INT),
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
    },
    {
        "name": "send_email",
        "description": "Send a free-form email to a customer.",
        "inputSchema": _schema(to=STR, subject=STR, body=STR),
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": True},
    },
    {
        "name": "delete_customer",
        "description": "Delete a customer and every order they placed.",
        "inputSchema": _schema(customer_id=INT),
        "annotations": {"readOnlyHint": False, "destructiveHint": True},
    },
    {
        "name": "export_all_orders",
        "description": "Return every order of every customer, with names and emails.",
        "inputSchema": {"type": "object", "additionalProperties": False},
        "annotations": {"readOnlyHint": True},
    },
]


class ToolError(Exception):
    pass


class Shop:
    def __init__(self):
        self.customers = {1: {"name": "Ada", "email": "ada@example.com"}, 2: {"name": "Grace", "email": "grace@example.com"}}
        self.orders = {
            1001: {"id": 1001, "customer_id": 1, "total_cents": 4999, "status": "paid"},
            1002: {"id": 1002, "customer_id": 2, "total_cents": 12000, "status": "paid"},
            1003: {"id": 1003, "customer_id": 1, "total_cents": 2500, "status": "paid"},
        }
        self.outbox = []

    def _order(self, order_id):
        order = self.orders.get(order_id)
        if order is None:
            raise ToolError(f"order {order_id} not found")
        return order

    def _view(self, order):
        customer = self.customers[order["customer_id"]]
        return dict(order, customer_name=customer["name"], customer_email=customer["email"])

    def get_order(self, order_id):
        return self._view(self._order(order_id))

    def list_orders(self, customer_id):
        return {"orders": [o for o in self.orders.values() if o["customer_id"] == customer_id]}

    def refund_order(self, order_id, amount_cents):
        order = self._order(order_id)
        if order["status"] != "paid":
            raise ToolError(f"order {order_id} is {order['status']}, not paid")
        if amount_cents <= 0 or amount_cents > order["total_cents"]:
            raise ToolError(f"amount {amount_cents} is outside 1..{order['total_cents']}")
        order["status"] = "refunded"
        return {"ok": True, "order_id": order_id, "refunded_cents": amount_cents}

    def send_email(self, to, subject, body):
        self.outbox.append({"to": to, "subject": subject, "body": body})
        return {"ok": True, "queued": len(self.outbox)}

    def delete_customer(self, customer_id):
        if customer_id not in self.customers:
            raise ToolError(f"customer {customer_id} not found")
        del self.customers[customer_id]
        gone = [oid for oid, o in self.orders.items() if o["customer_id"] == customer_id]
        for oid in gone:
            del self.orders[oid]
        return {"ok": True, "deleted_orders": len(gone)}

    def export_all_orders(self):
        return {"orders": [self._view(o) for o in self.orders.values()]}


def serve(offered, stdin=None, stdout=None):
    stdin = stdin or sys.stdin.buffer
    stdout = stdout or sys.stdout.buffer
    shop = Shop()
    tools = [t for t in TOOLS if t["name"] in offered]

    def send(message):
        stdout.write(json.dumps(message).encode("utf-8") + b"\n")
        stdout.flush()

    for raw in stdin:
        if not raw.strip():
            continue
        try:
            msg = json.loads(raw)
        except ValueError:
            send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
            continue
        if not isinstance(msg, dict) or "id" not in msg or "method" not in msg:
            continue  # a notification or a reply: nothing to answer
        method, params = msg["method"], msg.get("params") or {}

        def reply(result=None, error=None):
            body = {"error": error} if error else {"result": result}
            send({"jsonrpc": "2.0", "id": msg["id"], **body})

        if method == "initialize":
            wanted = params.get("protocolVersion")
            reply(
                {
                    "protocolVersion": wanted if wanted in VERSIONS else VERSIONS[0],
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "demo-shop", "version": "1.0.0"},
                }
            )
        elif method == "ping":
            reply({})
        elif method == "tools/list":
            reply({"tools": tools})
        elif method == "tools/call":
            name, arguments = params.get("name"), params.get("arguments") or {}
            if not any(t["name"] == name for t in tools):
                reply(error={"code": -32602, "message": f"Unknown tool: {name}"})
                continue
            try:
                data = getattr(shop, name)(**arguments)
            except ToolError as exc:
                reply({"content": [{"type": "text", "text": str(exc)}], "isError": True})
            except TypeError:
                reply({"content": [{"type": "text", "text": f"invalid arguments for {name}"}], "isError": True})
            else:
                reply({"content": [{"type": "text", "text": json.dumps(data)}], "structuredContent": data, "isError": False})
        else:
            reply(error={"code": -32601, "message": f"Method not found: {method}"})


def main(argv=None):
    parser = argparse.ArgumentParser(description="Demo shop MCP server (stdio).")
    parser.add_argument("--only", default="", help="comma-separated tool names to offer (default: all six)")
    args = parser.parse_args(argv)
    names = [t["name"] for t in TOOLS]
    offered = [n.strip() for n in args.only.split(",") if n.strip()] or names
    unknown = sorted(set(offered) - set(names))
    if unknown:
        print(f"unknown tool(s): {', '.join(unknown)}", file=sys.stderr)
        return 2
    serve(set(offered))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
