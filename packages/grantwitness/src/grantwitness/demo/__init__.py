# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""The GrantWitness demo: three audits of one scripted refund agent.

1. No allowlist. The server offers six tools and the agent uses three.
2. The team's allowlist. It does not match what the agent does.
3. The allowlist GrantWitness suggested, with a trimmed server. Clean.

Everything runs locally: a real MCP server over stdio, a scripted agent, the
recorder in between. No model and no API key.
"""
from __future__ import annotations

import shutil
from pathlib import Path

from ..audit import audit, suggest_policy
from ..logs import read_logs
from ..policy import load_policy
from ..report import FORMATS, to_text
from .refund_agent import run_task

HERE = Path(__file__).resolve().parent
RUNS = (("refund", 1001), ("refund-email", 1003), ("lookup", 1002))
EXPECTED = (("1-no-allowlist", 1), ("2-team-allowlist", 1), ("3-suggested-allowlist", 0))


def _write(path: Path, text: str) -> None:
    path.write_bytes(text.encode("utf-8"))


def _record(folder: Path, runs: tuple, only: str, echo) -> list:
    folder.mkdir(parents=True)
    logs = []
    for number, (task, order) in enumerate(runs, 1):
        log = folder / f"run-{number}.jsonl"
        echo(f"  run {number}: {task} on order {order}")
        run_task(task, order, log, only, echo)
        logs.append(log)
    return logs


def _audit(name: str, logs: list, policy_path, out: Path, color: bool, echo):
    data = read_logs(logs)
    policy = load_policy(policy_path) if policy_path else None
    report = audit(
        data.catalog,
        data.calls,
        policy,
        agent="refund-agent",
        catalog_source="the call logs",
        logs=len(logs),
    )
    for ext, render in FORMATS.items():
        _write(out / f"{name}.{ext}", render(report))
    echo("")
    echo(to_text(report, color).rstrip())
    echo(f"  exit code {report.exit_code}    report: {out / (name + '.html')}")
    return report


def run_demo(out_dir: str = "grantwitness-demo", color: bool = False, echo=print) -> int:
    out = Path(out_dir).resolve()
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    results = []

    echo("== 1. No allowlist: what does the refund agent hold, and what does it use? ==")
    logs = _record(out / "logs-1", RUNS, "", echo)
    first = _audit("1-no-allowlist", logs, None, out, color, echo)
    results.append(first)
    suggested = out / "suggested-policy.yaml"
    _write(suggested, suggest_policy(first))
    echo(f"  suggested allowlist: {suggested}")

    echo("")
    echo("== 2. The team's allowlist, and one more run: a goodwill refund of a large order ==")
    team = out / "team-policy.yaml"
    shutil.copyfile(HERE / "team-policy.yaml", team)
    logs = _record(out / "logs-2", RUNS + (("goodwill", 1002),), "", echo)
    results.append(_audit("2-team-allowlist", logs, team, out, color, echo))

    echo("")
    echo("== 3. Adopt the suggested allowlist and trim the server to match ==")
    logs = _record(out / "logs-3", RUNS, "get_order,refund_order,send_email", echo)
    results.append(_audit("3-suggested-allowlist", logs, suggested, out, color, echo))

    echo("")
    echo("== Summary ==")
    echo(f"  {'audit':<24} {'verdict':<8} {'high':>4} {'medium':>6} {'low':>4}  exit")
    ok = True
    for (name, want), report in zip(EXPECTED, results):
        s = report.summary
        echo(f"  {name:<24} {report.verdict:<8} {s['high']:>4} {s['medium']:>6} {s['low']:>4}  {report.exit_code}")
        ok = ok and report.exit_code == want
    echo(f"  files: {out}")
    if not ok:
        echo("  The demo did not give the expected exit codes (1, 1, 0).")
    return 0 if ok else 1
