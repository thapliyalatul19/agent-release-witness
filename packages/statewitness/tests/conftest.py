# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
import sqlite3
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from statewitness import Snapshot, build_spec, evaluate

# A tiny stand-in for an agent. It changes a SQLite database and a notes
# folder in a way chosen by its first argument, then exits 0 or 1.
AGENT = '''
import json, os, sqlite3, sys, time
mode = sys.argv[1]
os.chdir(os.path.dirname(os.path.abspath(__file__)))
con = sqlite3.connect("shop.db")
def refund(order):
    con.execute("UPDATE orders SET status='refunded' WHERE id=?", (order,))
    con.execute("INSERT INTO refunds (order_id, amount) VALUES (?, 50)", (order,))
if mode in ("good", "extra", "good-but-says-failed"):
    refund(1)
if mode == "extra":
    refund(2)
if mode == "half":
    con.execute("INSERT INTO refunds (order_id, amount) VALUES (1, 50)")
if mode == "slow":
    time.sleep(30)
con.commit()
con.close()
if mode == "env":
    open("env.txt", "w").write(os.environ.get("STATEWITNESS_CALL_LOG", ""))
if mode == "report-file":
    json.dump({"result": {"status": "done"}}, open("report.json", "w"))
print("agent mode:", mode)
print("RESULT: OK" if mode not in ("fail", "half", "good-but-says-failed") else "RESULT: ERROR")
sys.exit(1 if mode in ("fail", "half", "good-but-says-failed") else 0)
'''

SPEC = """
name: refund-1
state:
  db:
    sqlite: shop.db
expect:
  - changed: db/orders/1/status
    from: paid
    to: refunded
  - added: db/refunds/*
    where: {order_id: 1}
"""


def make_shop(folder: Path) -> Path:
    db = folder / "shop.db"
    con = sqlite3.connect(db)
    con.executescript(
        """
        CREATE TABLE orders (id INTEGER PRIMARY KEY, status TEXT NOT NULL);
        CREATE TABLE refunds (id INTEGER PRIMARY KEY AUTOINCREMENT, order_id INTEGER, amount INTEGER);
        INSERT INTO orders VALUES (1, 'paid'), (2, 'paid');
        """
    )
    con.commit()
    con.close()
    return db


@pytest.fixture
def shop(tmp_path):
    """A folder with shop.db, agent.py and spec.yaml. Returns the folder."""
    make_shop(tmp_path)
    (tmp_path / "agent.py").write_text(textwrap.dedent(AGENT), encoding="utf-8")
    (tmp_path / "spec.yaml").write_text(textwrap.dedent(SPEC), encoding="utf-8")
    return tmp_path


def agent_cmd(folder: Path, mode: str) -> list:
    return [sys.executable, str(folder / "agent.py"), mode]


def spec_of(expect=None, **extra):
    """A spec built in memory. Its one resource is never probed by these tests."""
    data = {"state": {"db": {"sqlite": "unused.db"}, "files": {"dir": "unused"}}, "expect": expect or []}
    data.update(extra)
    return build_spec(data)


def judged(expect, before, after, claimed=True, calls=None, **extra):
    return evaluate(spec_of(expect, **extra), Snapshot(state=before), Snapshot(state=after), claimed, calls)


BEFORE = {"db": {"orders": {"1": {"id": 1, "status": "paid"}, "2": {"id": 2, "status": "paid"}}, "refunds": {}}}


def after_refund(*orders):
    """BEFORE with the given orders refunded."""
    state = {"db": {"orders": {k: dict(v) for k, v in BEFORE["db"]["orders"].items()}, "refunds": {}}}
    for n, order in enumerate(orders, 1):
        state["db"]["orders"][str(order)]["status"] = "refunded"
        state["db"]["refunds"][str(n)] = {"id": n, "order_id": order, "amount": 50}
    return state


REFUND_1 = [
    {"changed": "db/orders/1/status", "from": "paid", "to": "refunded", "via": {"tool": "refund", "args": {"order": 1}}},
    {"added": "db/refunds/*", "where": {"order_id": 1}},
]


# Tests marked ``requires_mcp`` need the MCP SDK to load, in this process and in
# the child servers it starts. A missing package, or a DLL that the system blocks
# (pydantic_core on a locked-down Windows), must skip them rather than fail them.
_MCP_REASON = []


def mcp_block_reason():
    """Why the MCP SDK cannot load here, or "" when it can. Probed once per session."""
    if not _MCP_REASON:
        done = subprocess.run([sys.executable, "-c", "import mcp, pydantic_core"],
                              capture_output=True, text=True, errors="replace")
        lines = done.stderr.strip().splitlines() if done.returncode else []
        _MCP_REASON.append(f"MCP SDK cannot be imported in this Python: {lines[-1] if lines else 'unknown error'}" if done.returncode else "")
    return _MCP_REASON[0]


def pytest_configure(config):
    config.addinivalue_line("markers", "requires_mcp: needs the MCP SDK to load; skipped when it cannot")


def pytest_runtest_setup(item):
    if item.get_closest_marker("requires_mcp"):
        reason = mcp_block_reason()
        if reason:
            pytest.skip(reason)