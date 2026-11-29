# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Command-line entry points for MCP CallWitness."""
import argparse
import asyncio
import json
import os
import sys
import tempfile
from importlib.resources import files
from pathlib import Path

from . import __version__
from .acquire import capture_stdio, catalog_from_events, import_calls
from .engine import InputError, analyze
from .jsonio import loads
from .report import render_html


def read_json(path):
    try:
        with path.open(encoding="utf-8-sig") as stream:
            return loads(stream.read())
    except json.JSONDecodeError as error:
        raise InputError(f"Invalid JSON in {path.name} at line {error.lineno}, column {error.colno}.") from None
    except UnicodeError:
        raise
    except ValueError as error:
        raise InputError(str(error)) from None


def _encode(data):
    return json.dumps(data, indent=2, ensure_ascii=True, allow_nan=False) + "\n"


def _distinct_paths(inputs, outputs):
    used = [path.resolve() for path in inputs]
    for path in outputs:
        if path is None:
            continue
        target = path.resolve()
        if target in used or any(target.exists() and p.exists() and target.samefile(p) for p in used):
            raise InputError("Use distinct paths for inputs and report destinations.")
        if target.exists() and not target.is_file():
            raise InputError("An output path names a directory or special file.")
        used.append(target)


def _write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".callwitness-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(content)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _label(value):
    # Keep control characters in caller-chosen labels off the terminal.
    return json.dumps(str(value), ensure_ascii=True)[1:-1]


def _verdict(report):
    summary = report["summary"]
    if summary["regression"]:
        return 1
    if not summary["retained"]:
        return 2
    return 0


def _print_report(report):
    counts = report["summary"]
    code = _verdict(report)
    if code == 1:
        headline = "BLOCK | Previously valid calls now fail"
    elif code == 2:
        headline = "INCONCLUSIVE | No calls valid against the baseline"
    else:
        headline = "PASS | No regressions in the recorded calls"
    print(headline)
    print(f'{counts["total"]} calls | {counts["regression"]} regressions | {counts["retained"]} retained'
          f' | {counts["baseline_invalid"]} invalid in both | {counts["recovered"]} recovered')
    for call in report["calls"]:
        if call["status"] != "regression":
            continue
        for issue in call["after"]:
            path = _label(issue["path"]) or "(root)"
            print(f'  {_label(call["workflow"])} / {_label(call["id"])}'
                  f' | {_label(call["tool"])} | {path} | {_label(issue["message"])}')
    unobserved = report["coverage"]["unobserved_candidate_tools"]
    if unobserved:
        print("Candidate tools with no recorded calls: " + ", ".join(map(_label, unobserved)))


def run_check(args):
    _distinct_paths([args.baseline, args.candidate, *args.calls], [args.html, args.json])
    combined = {"version": 1, "calls": []}
    for path in args.calls:
        data = read_json(path)
        if (not isinstance(data, dict) or type(data.get("version")) is not int
                or data["version"] != 1 or not isinstance(data.get("calls"), list)
                or not data["calls"]):
            raise InputError(f"Expected a nonempty version 1 corpus in {_label(path.name)}.")
        combined["calls"].extend(data["calls"])
    report = analyze(read_json(args.baseline), read_json(args.candidate), combined)
    if args.json:
        _write(args.json, _encode(report))
    if args.html:
        _write(args.html, render_html(report))
    _print_report(report)
    return _verdict(report)


def run_import(args):
    _distinct_paths([args.trace], [args.out])
    with args.trace.open(encoding="utf-8-sig") as stream:
        corpus = import_calls(stream, args.workflow)
    _write(args.out, _encode(corpus))
    print(f'Imported {len(corpus["calls"])} calls into {_label(args.out)}.')
    capture = corpus.get("capture")
    if capture and capture["status"] != "complete":
        print(f'Warning: the recording is {capture["status"]}: ' + "; ".join(capture["reasons"][:3]), file=sys.stderr)
    return 0


def run_snapshot(args):
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if args.from_events:
        if command:
            raise InputError("Give a server command or --from-events, not both.")
        _distinct_paths([args.from_events], [args.out])
        with args.from_events.open(encoding="utf-8-sig") as stream:
            catalog = catalog_from_events(stream)
        _write(args.out, _encode(catalog))
        print(f'Read {len(catalog["tools"])} tool schemas from {_label(args.from_events)} into {_label(args.out)}.')
        return 0
    if not command:
        raise InputError("Supply a local server executable after --.")
    _distinct_paths([], [args.out])
    catalog = asyncio.run(capture_stdio(command, timeout=args.timeout))
    _write(args.out, _encode(catalog))
    print(f'Captured {len(catalog["tools"])} tool schemas in {_label(args.out)}.')
    return 0


def run_demo(args):
    sample = files("callwitness").joinpath("demo_data")
    corp = {"version": 1, "calls": []}
    output = {}
    for flow in ("incident-triage", "shift-handoff"):
        filename = f"{flow}.ndjson"
        output[filename] = sample.joinpath(filename).read_text(encoding="utf-8")
        corp["calls"].extend(import_calls(output[filename].splitlines(), flow)["calls"])
    output["calls.json"] = _encode(corp)
    catalogs = {}
    for stage in ("baseline", "breaking", "fixed"):
        name = f"{stage}.json"
        output[name] = sample.joinpath(name).read_text(encoding="utf-8")
        catalogs[stage] = json.loads(output[name])

    for stage, expected in (("baseline", 0), ("breaking", 1), ("fixed", 0)):
        report = analyze(catalogs["baseline"], catalogs[stage], corp)
        if _verdict(report) != expected:
            raise InputError("The bundled demonstration did not produce its expected verdict.")
        print(f"\n{stage.upper()}  (gate exit {_verdict(report)})")
        _print_report(report)
        output[f"{stage}.report.json"] = _encode(report)
        output[f"{stage}.html"] = render_html(report)

    for name, content in output.items():
        target = args.out / name
        if target.is_symlink() or (target.exists() and (not target.is_file() or target.read_bytes() != content.encode("utf-8"))):
            raise InputError(f"Demo destination already contains different content at {_label(name)}. Choose a new --out directory.")
    for name, content in output.items():
        target = args.out / name
        if not target.exists():
            _write(target, content)
    print(f"\nOpen {_label(args.out / 'breaking.html')} to inspect affected workflows.")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="callwitness", description="Find recorded MCP calls that a schema upgrade would reject.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="action", required=True)
    check = commands.add_parser("check", help="Compare recorded arguments with two tool catalogs")
    check.add_argument("baseline", type=Path)
    check.add_argument("candidate", type=Path)
    check.add_argument("calls", type=Path, nargs="+", help="One or more version 1 call corpora")
    check.add_argument("--html", type=Path, metavar="FILE", help="Write a standalone HTML report")
    check.add_argument("--json", type=Path, metavar="FILE", help="Write a versioned JSON report")
    check.set_defaults(run=run_check)
    ingest = commands.add_parser("import", help="Extract tools/call requests from a raw JSON-RPC NDJSON trace")
    ingest.add_argument("trace", type=Path)
    ingest.add_argument("--workflow", required=True)
    ingest.add_argument("--out", type=Path, required=True)
    ingest.set_defaults(run=run_import)
    snapshot = commands.add_parser("snapshot", help="Discover input schemas from a local stdio MCP server")
    snapshot.add_argument("--out", required=True, type=Path)
    snapshot.add_argument("--from-events", type=Path, metavar="FILE",
                          help="Read the schemas from an arw record events.ndjson instead of starting a server")
    snapshot.add_argument("--timeout", type=float, default=15, help="Discovery deadline in seconds (default: 15)")
    snapshot.add_argument("command", nargs=argparse.REMAINDER, help="-- executable [server arguments ...]")
    snapshot.set_defaults(run=run_snapshot)
    demo = commands.add_parser("demo", help="Run the bundled baseline, breaking upgrade and fix")
    demo.add_argument("--out", type=Path, default=Path("callwitness-demo"))
    demo.set_defaults(run=run_demo)
    args = parser.parse_args(argv)
    try:
        return args.run(args)
    except UnicodeError:
        print("callwitness: input must be UTF-8 text.", file=sys.stderr)
    except RecursionError:
        print("callwitness: input exceeds supported nesting depth.", file=sys.stderr)
    except (ValueError, OSError) as error:
        print(f"callwitness: {_label(error)}", file=sys.stderr)
    return 2
