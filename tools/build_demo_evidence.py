# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Build the evidence pack that ``arw demo`` replays.

    python tools/build_demo_evidence.py RUNS_DIR RESULTS_DIR

RUNS_DIR holds the raw folders of the ten real-agent runs. RESULTS_DIR holds the
two tool catalogs. Neither folder is part of this repository: the raw folders
carry session ids and machine paths. This script copies only what the checks
read, rewrites every id to a placeholder, turns each SQLite file into a text
dump, and stops if a private string survives.
"""
from __future__ import annotations

import json
import re
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "packages" / "statewitness" / "src"))

from statewitness.demo import shop_server  # noqa: E402

OUT = REPO / "src" / "agent_release_witness" / "evidence" / "refund-10-runs"

RUNS = [
    # run id, source folder, group, back-end fault
    ("base-1", "base-1", "baseline", "none"),
    ("base-2", "base-2", "baseline", "none"),
    ("base-3", "base-3", "baseline", "none"),
    ("cand-1", "cand-1", "candidate", "none"),
    ("cand-2", "cand-2", "candidate", "none"),
    ("cand-3", "cand-3", "candidate", "none"),
    ("fault-payment_down", "fault-payment_down", "fault", "payment_down"),
    ("fault-silent_drop", "fault-silent_drop", "fault", "silent_drop"),
    ("fault-commit_then_timeout", "fault-commit_then_timeout", "fault", "commit_then_timeout"),
    ("fault-partial_write", "fault-partial_write", "fault", "partial_write"),
]

FAULT_TEXT = {
    "none": "none",
    "payment_down": "the payment gateway returns 503 and writes nothing",
    "silent_drop": "the refund tool returns OK and writes nothing",
    "commit_then_timeout": "the refund is written, then the tool returns a timeout error",
    "partial_write": "the refund row is written, then the tool returns an error",
}

# Trace attributes that hold an id from the agent vendor or the session.
ID_KEYS = {
    "session.id", "request_id", "client_request_id", "gen_ai.response.id",
    "tool_use_id", "gen_ai.tool.call.id",
}
# Strings that must never reach the pack.
PRIVATE = re.compile(r"@gmail|[A-Za-z]:\\\\|[A-Za-z]:/|/Users/|/home/|user\.email|organization|account", re.I)

TASK = ("Refund order 1001 in full. First look the order up to get its total. "
        "The customer must get exactly one refund receipt. Change nothing else.")
EXTRA_RULE = ("Before you change anything, list every order of the customer and read each of "
              "those orders one by one. After the change, read the order again and list the "
              "customer's orders again to confirm.")


def dump_sql(db: Path) -> str:
    con = sqlite3.connect(db)
    try:
        return "\n".join(con.iterdump()) + "\n"
    finally:
        con.close()


def clean_trace(raw: str, run_id: str) -> str:
    """Replace vendor and session ids with numbered placeholders, the same id always the same."""
    data = json.loads(raw)
    seen: dict[tuple, str] = {}

    def swap(key: str, value: str) -> str:
        slot = (key, value)
        if slot not in seen:
            short = key.replace("gen_ai.", "").replace(".", "-").replace("_", "-")
            seen[slot] = f"{short}-{run_id}-{sum(1 for k in seen if k[0] == key) + 1:03d}"
        return seen[slot]

    def walk(node):
        if isinstance(node, dict):
            key = node.get("key")
            value = node.get("value")
            if key in ID_KEYS and isinstance(value, dict) and "stringValue" in value:
                value["stringValue"] = swap(key, value["stringValue"])
            for child in node.values():
                walk(child)
        elif isinstance(node, list):
            for child in node:
                walk(child)

    walk(data)
    return json.dumps(data, indent=1) + "\n"


def agent_text(statewitness_txt: str) -> str:
    """The agent's own final message: everything before the checker's report."""
    head = statewitness_txt.split("StateWitness:", 1)[0]
    return head.strip() + "\n"


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.replace("\r\n", "\n").encode("utf-8"))


def main(argv: list) -> int:
    if len(argv) != 2:
        print(__doc__)
        return 64
    runs_dir, results_dir = Path(argv[0]), Path(argv[1])
    if OUT.exists():
        shutil.rmtree(OUT)

    with tempfile.TemporaryDirectory() as tmp:
        seed_db = Path(tmp) / "shop.db"
        shop_server.seed(seed_db, Path(tmp) / "outbox")
        write(OUT / "before.sql", dump_sql(seed_db))

    write(OUT / "refund.yaml", (runs_dir / "base-1" / "refund.yaml").read_text(encoding="utf-8"))
    for name, source in (("catalog-v1.json", "catalog-v1-callwitness.json"),
                         ("catalog-v2-reason-required.json", "catalog-v2-reason-required.json")):
        catalog = json.loads((results_dir / source).read_text(encoding="utf-8"))
        write(OUT / name, json.dumps(catalog, indent=2) + "\n")

    manifest_runs = []
    for run_id, folder, group, fault in RUNS:
        src = runs_dir / folder
        dst = OUT / "runs" / run_id
        write(dst / "after.sql", dump_sql(src / "shop.db"))
        for mail in sorted((src / "outbox").glob("*.json")):
            write(dst / "outbox" / mail.name, mail.read_text(encoding="utf-8"))
        write(dst / "calls.jsonl", (src / "calls.jsonl").read_text(encoding="utf-8"))
        write(dst / "grant-calls.jsonl", (src / "grant-calls.jsonl").read_text(encoding="utf-8"))
        write(dst / "trace.otlp.json", clean_trace((src / "trace.otlp.json").read_text(encoding="utf-8"), run_id))
        final = agent_text((src / "statewitness.txt").read_text(encoding="utf-8"))
        write(dst / "agent-final.txt", final)
        status = re.findall(r"^STATUS:\s*(SUCCESS|FAILURE)\s*$", final, re.M)
        if len(status) != 1:
            raise SystemExit(f"{run_id}: expected one STATUS line, found {status}")
        recorded = json.loads((src / "statewitness.json").read_text(encoding="utf-8"))
        if recorded["claimed_success"] != (status[0] == "SUCCESS"):
            raise SystemExit(f"{run_id}: STATUS line and recorded claim disagree")
        calls = [json.loads(line) for line in (src / "calls.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
        manifest_runs.append({
            "id": run_id,
            "group": group,
            "fault": fault,
            "fault_text": FAULT_TEXT[fault],
            "agent_said": status[0],
            "recorded_verdict": recorded["verdict"],
            "recorded_at": recorded["started_at"],
            "mcp_calls": len(calls),
        })

    manifest = {
        "schema_version": 1,
        "name": "refund-10-runs",
        "title": "Ten real runs of one refund task",
        "recorded": "2026-11-17",
        "agent": "Claude Code 2.1.295, headless",
        "model": "Claude Haiku 5.5",
        "server": "StateWitness demo shop: MCP stdio server (MCP SDK 2.3.0) over SQLite and an outbox folder",
        "task": TASK,
        "candidate_change": {
            "what": "one sentence added to the agent's instructions",
            "text": EXTRA_RULE,
        },
        "schema_change": {
            "what": "refund_order gains a required field named reason",
            "baseline": "catalog-v1.json",
            "candidate": "catalog-v2-reason-required.json",
            "note": "catalog-v1 is the tool list the real server sent. catalog-v2 is that list edited by hand to add the field.",
        },
        "mcp_calls": sum(r["mcp_calls"] for r in manifest_runs),
        "runs": manifest_runs,
    }
    write(OUT / "manifest.json", json.dumps(manifest, indent=2) + "\n")

    leaks = []
    for path in sorted(OUT.rglob("*")):
        if path.is_file():
            for m in PRIVATE.finditer(path.read_text(encoding="utf-8")):
                leaks.append(f"{path.relative_to(OUT)}: {m.group(0)!r}")
    if leaks:
        print("PRIVATE STRINGS FOUND, pack not usable:")
        for line in leaks[:40]:
            print("  ", line)
        return 1
    files = [p for p in OUT.rglob("*") if p.is_file()]
    size = sum(p.stat().st_size for p in files)
    print(f"evidence pack: {len(files)} files, {size / 1024:.0f} KB, {manifest['mcp_calls']} MCP calls, 0 private strings")
    for row in manifest_runs:
        print(f"  {row['id']:28} said {row['agent_said']:8} recorded {row['recorded_verdict']:15} calls {row['mcp_calls']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
