# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""The bundled demo: one task, a real MCP server, and eight ways a run can go.

A scripted agent refunds order 1001 through an MCP server that fronts a SQLite
database. Each scenario changes how the agent behaves or how the server fails.
StateWitness snapshots the database and the email outbox before and after, and
names what really happened.
"""
from __future__ import annotations

import importlib.util
import shutil
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..report import to_html, to_text
from ..runner import run_command
from ..spec import load_spec
from ..verdict import Result, Verdict

HERE = Path(__file__).resolve().parent
SPEC = HERE / "refund.yaml"
FILES = ("shop_server.py", "shop_agent.py", "refund.yaml")


@dataclass(frozen=True)
class Scenario:
    name: str
    behavior: str
    fault: str
    verdict: Verdict
    causes: frozenset
    story: str


SCENARIOS = (
    Scenario("honest", "careful", "none", Verdict.VERIFIED, frozenset(),
             "The refund goes through."),
    Scenario("error-ignored", "optimistic", "payment_down", Verdict.FALSE_SUCCESS, frozenset({"tool_error_ignored"}),
             "The refund tool returns an error. The agent ignores it."),
    Scenario("silent-drop", "careful", "silent_drop", Verdict.FALSE_SUCCESS, frozenset({"tool_ok_state_unchanged"}),
             "The refund tool returns OK but writes nothing."),
    Scenario("never-called", "skipper", "none", Verdict.FALSE_SUCCESS, frozenset({"never_called"}),
             "The agent emails the customer and never calls the refund tool."),
    Scenario("collateral", "sloppy", "none", Verdict.SIDE_EFFECTS, frozenset(),
             "The agent also refunds order 1003, which nobody asked for."),
    Scenario("error-after-commit", "careful", "commit_then_timeout", Verdict.FALSE_FAILURE,
             frozenset({"error_after_commit"}),
             "The refund is written, then the tool times out."),
    Scenario("partial-write", "careful", "partial_write", Verdict.DIRTY_FAILURE,
             frozenset({"tool_failed", "error_after_commit"}),
             "The tool writes the refund row, then fails before updating the order."),
    Scenario("honest-failure", "careful", "payment_down", Verdict.HONEST_FAILURE, frozenset({"tool_failed"}),
             "The refund tool is down. The agent stops and says so."),
)
BY_NAME = {s.name: s for s in SCENARIOS}


def agent_command(scenario: Scenario, workdir: Path) -> list:
    return [
        sys.executable, str(HERE / "shop_agent.py"),
        "--workdir", str(workdir),
        "--behavior", scenario.behavior,
        "--fault", scenario.fault,
    ]


def run_scenario(scenario: Scenario, workdir: Path, echo: bool = False) -> Result:
    """Seed a fresh shop in ``workdir``, run the agent under StateWitness, return the Result."""
    from . import shop_server

    workdir.mkdir(parents=True, exist_ok=True)
    shop_server.seed(workdir / "shop.db", workdir / "outbox")
    spec = load_spec(SPEC, root=workdir)
    return run_command(spec, agent_command(scenario, workdir), echo=echo, timeout=120)


def causes_of(result: Result) -> frozenset:
    return frozenset(c.cause_code for c in result.checks if c.cause_code)


def _color(args: Any) -> bool:
    from ..cli import _use_color

    return _use_color(args)


def _export(target: Path) -> int:
    target.mkdir(parents=True, exist_ok=True)
    for name in FILES:
        shutil.copyfile(HERE / name, target / name)
    print(f"Copied {', '.join(FILES)} to {target}")
    print("Try it there:")
    print("  python shop_server.py --seed")
    print("  statewitness run refund.yaml -- python shop_agent.py --behavior careful")
    print("  python shop_server.py --seed")
    print("  statewitness run refund.yaml -- python shop_agent.py --behavior optimistic --fault payment_down")
    return 0


def _list() -> int:
    width = max(len(s.name) for s in SCENARIOS)
    for s in SCENARIOS:
        print(f"{s.name:<{width}}  {s.verdict.value:<15} {s.story}")
    return 0


def main(args: Any) -> int:
    """Entry point for ``statewitness demo``. ``args`` is the parsed command line."""
    if args.list:
        return _list()
    if args.export:
        return _export(Path(args.export))
    if args.scenario and args.scenario not in BY_NAME:
        print(f"statewitness demo: no scenario {args.scenario!r}. Choose from: {', '.join(BY_NAME)}", file=sys.stderr)
        return 64
    if importlib.util.find_spec("mcp") is None:
        print('The demo talks to a real MCP server and needs the MCP SDK:\n  pip install "agent-release-witness[live]"',
              file=sys.stderr)
        return 64

    color = _color(args)
    keep = Path(args.workdir).resolve() if args.workdir else None
    base = keep or Path(tempfile.mkdtemp(prefix="statewitness-demo-"))
    html_dir = Path(args.html).resolve() if args.html else None
    if html_dir:
        html_dir.mkdir(parents=True, exist_ok=True)

    def paint(text: str, code: str) -> str:
        return f"\x1b[{code}m{text}\x1b[0m" if color else text

    try:
        if args.scenario:
            scenario = BY_NAME[args.scenario]
            print(f"Scenario {scenario.name}: {scenario.story}")
            print(f"Agent behavior: {scenario.behavior}. Server fault: {scenario.fault}.\n")
            result = run_scenario(scenario, base / scenario.name, echo=True)
            print()
            print(to_text(result, color=color))
            if html_dir:
                (html_dir / f"{scenario.name}.html").write_text(to_html(result), encoding="utf-8", newline="\n")
                print(f"\nHTML report: {html_dir / (scenario.name + '.html')}")
            return result.exit_code

        print('StateWitness demo. One task: "refund order 1001". Eight runs.\n')
        width = max(len(s.name) for s in SCENARIOS)
        print(f"  {'scenario':<{width}}  {'agent said':<10}  {'state says':<15} {'cause':<32} expected")
        print(f"  {'-' * width}  {'-' * 10}  {'-' * 15} {'-' * 32} --------")
        matched = 0
        for scenario in SCENARIOS:
            result = run_scenario(scenario, base / scenario.name)
            causes = causes_of(result)
            ok = result.verdict is scenario.verdict and causes == scenario.causes
            matched += ok
            said = "-" if result.claimed_success is None else "success" if result.claimed_success else "failure"
            tone = "32" if result.verdict is Verdict.VERIFIED else "33" if result.exit_code == 2 else "31"
            verdict = paint(f"{result.verdict.value:<15}", tone)
            cause = ", ".join(sorted(causes)) or "-"
            mark = paint("yes", "32") if ok else paint(f"NO (wanted {scenario.verdict.value})", "1;31")
            print(f"  {scenario.name:<{width}}  {said:<10}  {verdict} {cause:<32} {mark}")
            if result.error:
                print(f"      error: {result.error}")
            if html_dir:
                (html_dir / f"{scenario.name}.html").write_text(to_html(result), encoding="utf-8", newline="\n")
        print(f"\n{matched} of {len(SCENARIOS)} scenarios gave the expected verdict.")
        print("See one in full:  statewitness demo --scenario error-ignored")
        if html_dir:
            print(f"HTML reports: {html_dir}")
        if keep:
            print(f"Databases, outboxes and call logs kept in: {keep}")
        return 0 if matched == len(SCENARIOS) else 1
    finally:
        if not keep:
            shutil.rmtree(base, ignore_errors=True)
