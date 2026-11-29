# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""The ``arw`` command: one demo, and one door to each of the seven tools."""
from __future__ import annotations

import argparse
import importlib
import sys
from pathlib import Path
from typing import Optional

from . import __version__

# arw name -> (module with main(argv), what it answers)
TOOLS = {
    "state": ("statewitness.cli", "Did the agent change what it said it changed?"),
    "mcp": ("callwitness.cli", "Which recorded tool calls does a schema change reject?"),
    "grant": ("grantwitness.cli", "Which tools does the agent hold and never use?"),
    "cost": ("agentcostwitness.cli", "Did a change raise calls, tokens or time per task?"),
    "gate": ("gatewitness.cli", "One release decision from all the result files."),
    "forensics": ("incident_forensics.cli", "A timeline and report from one failed trace."),
    "aiops": ("alertpack.__main__", "Alert-silencing scenarios judged against Alertmanager state."),
}

EXIT_USAGE = 64


def _tools_text() -> str:
    lines = ["arw demo            replay ten recorded real-agent runs offline, no keys", ""]
    for name, (_, what) in TOOLS.items():
        lines.append(f"arw {name:<15} {what}")
    lines.append("")
    lines.append("arw record          record one MCP server's tools and calls to events.ndjson")
    lines.append("")
    lines.append("Add --help after any of them, for example: arw state --help")
    return "\n".join(lines)


def _passthrough(name: str, argv: list) -> int:
    module = importlib.import_module(TOOLS[name][0])
    old = sys.argv[0]
    sys.argv[0] = f"arw {name}"
    try:
        code = module.main(argv)
    except SystemExit as stop:
        code = stop.code
    finally:
        sys.argv[0] = old
    if code is None:
        return 0
    return code if isinstance(code, int) else 1


def _record_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="arw record",
        description="Put the recorder between an agent and an MCP stdio server. "
        "It forwards every byte unchanged and appends events.ndjson to the folder.",
        usage="arw record [--out DIR] [--no-arguments] -- <server command...>",
    )
    parser.add_argument("--out", default="arw-record", metavar="DIR", help="folder for events.ndjson (default: arw-record)")
    parser.add_argument("--no-arguments", action="store_true", help="record argument names only, never values or result text")
    return parser


def _run_record(argv: list) -> int:
    from .recorder import EVENTS_NAME, run_recorder

    head, command = (argv[: argv.index("--")], argv[argv.index("--") + 1:]) if "--" in argv else (argv, [])
    parser = _record_parser()
    try:
        args = parser.parse_args(head)
    except SystemExit as stop:
        return 0 if stop.code in (0, None) else EXIT_USAGE
    if not command:
        sys.stderr.write("arw record: give the server command after `--`, for example: arw record -- python server.py\n")
        return EXIT_USAGE
    return run_recorder(command, Path(args.out) / EVENTS_NAME, not args.no_arguments, "arw record")


def main(argv: Optional[list] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in TOOLS:
        return _passthrough(argv[0], argv[1:])
    if argv and argv[0] == "record":
        return _run_record(argv[1:])

    parser = argparse.ArgumentParser(
        prog="arw",
        description="Agent Release Witness: check an agent's work against real state before a release.",
        epilog=_tools_text(),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"arw {__version__}")
    sub = parser.add_subparsers(dest="cmd", metavar="command")
    demo = sub.add_parser("demo", help="replay ten recorded real-agent runs offline and write a report")
    demo.add_argument("--out", default="arw-demo", metavar="DIR", help="folder for the evidence copy, results and report (default: arw-demo)")
    demo.add_argument("--no-color", action="store_true", help="plain terminal output")
    sub.add_parser("record", help="record one MCP server's tools and calls to events.ndjson: arw record [--out DIR] -- <server command>")
    sub.add_parser("tools", help="list the seven tools and what each one answers")

    try:
        args = parser.parse_args(argv)
    except SystemExit as stop:
        return 0 if stop.code in (0, None) else EXIT_USAGE
    if args.cmd == "demo":
        from .demo import run_demo
        return run_demo(Path(args.out), color=not args.no_color and sys.stdout.isatty())
    if args.cmd == "tools":
        print(_tools_text())
        return 0
    parser.print_help()
    return 0
