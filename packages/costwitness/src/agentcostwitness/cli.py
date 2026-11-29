# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Command-line entry points. No API calls, servers, or telemetry upload."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import replace
from pathlib import Path

from . import __version__
from .artifacts import write_reports
from .compare import Observed, compare
from .config import load_policy, load_prices
from .insight_options import InsightOptions, add_insight_arguments, options_from_args
from .demo import run_demo
from .ingest import DEFAULT_TASK_ID, INPUT_FORMATS, load_dataset
from .measure import ATTEMPT_ATTRIBUTE, RETRY_ATTRIBUTE, TASK_ATTRIBUTE, Measurement
from .model import TRANSCRIPT_METRICS
from .model import InputError
from .report import render_terminal
from .scan import Filters, looks_like_transcripts, parse_day, scan_side
from .summary import BY_CHOICES, RANK_CHOICES, render_summary, summarise


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        # argparse's default message can contain an untrusted argument or path.
        raise InputError("Invalid command arguments; run agentcostwitness --help or the command's --help.")


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="agentcostwitness", description="Compare recorded agent task runs and check local release budgets.")
    parser.add_argument("--version", action="version", version=f"agentcostwitness {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("compare", help="Compare OTLP / Console JSON trace exports or agent transcripts (Claude Code sessions, Claude Code OpenTelemetry exports, Codex rollouts).")
    check.add_argument("--baseline", nargs="+", type=Path, required=True, help="Trace files or trace-only directories for the baseline. A Claude Code project folder of session transcripts works.")
    check.add_argument("--candidate", nargs="+", type=Path, required=True, help="Trace files or trace-only directories for the candidate.")
    check.add_argument("--input-format", choices=INPUT_FORMATS, default="auto", help="Trace format (default: auto-detect each file).")
    check.add_argument("--task-id", default=None, help=f"Task name given to every agent transcript read (default: {DEFAULT_TASK_ID}, so each side's transcripts count as repetitions of one task). Ignored for OTLP files, which carry their own task attribute.")
    check.add_argument("--prices", type=Path, help="Dated YAML price file; omitted prices leave money unknown.")
    check.add_argument("--policy", type=Path, help="YAML budgets; default: cost +15%%, max 40 model calls, at least 3 runs per side.")
    check.add_argument("--out", type=Path, default=Path("report-output"), help="Output directory (default: report-output).")
    check.add_argument("--task-attribute", default=TASK_ATTRIBUTE, help="Explicit task identifier attribute.")
    check.add_argument("--retry-attribute", default=RETRY_ATTRIBUTE, help="Boolean retry marker attribute on each observed call.")
    check.add_argument("--attempt-attribute", default=ATTEMPT_ATTRIBUTE, help="Alternative one-based attempt ordinal attribute.")
    check.add_argument("--allow-single-sample", action="store_true", help="Explicitly allow one run per side to decide a budget.")
    check.add_argument("--show-labels", action="store_true", help="Show task/model/tool identifiers. Agent transcripts are your own files and already show them; OTLP exports stay hashed without this flag.")
    check.add_argument("--hash-labels", action="store_true", help="Replace task, model, tool and project names by stable hashes, also for agent transcripts.")
    for side in ("baseline", "candidate"):
        check.add_argument(f"--{side}-since", metavar="DATE", help=f"Keep {side} runs that start on or after this UTC date (YYYY-MM-DD). Agent transcripts only.")
        check.add_argument(f"--{side}-until", metavar="DATE", help=f"Keep {side} runs that start on or before this UTC date (YYYY-MM-DD).")
    _add_selection(check)
    add_insight_arguments(check)
    check.add_argument("--overwrite", action="store_true", help="Replace existing result.json/report.html files only.")
    summary = commands.add_parser("summary", help="Where the tokens go: counts by project, model or kind for a folder of agent transcripts (no prompt text).")
    summary.add_argument("paths", nargs="+", type=Path, help="Transcript files or folders (a Claude Code projects folder works).")
    summary.add_argument("--since", metavar="DATE", help="Keep runs that start on or after this UTC date (YYYY-MM-DD).")
    summary.add_argument("--until", metavar="DATE", help="Keep runs that start on or before this UTC date (YYYY-MM-DD).")
    summary.add_argument("--by", choices=BY_CHOICES, default="project", help="Group by project folder, model, kind (main, sub-agent, advisor) or entry point (default: project).")
    summary.add_argument("--top", type=int, default=10, metavar="N", help="List the N most expensive runs with a one-line reason (default: 10; 0 = none).")
    summary.add_argument("--rank-by", choices=RANK_CHOICES, default="auto", help="Rank the top runs by cost (with --prices), total tokens, cache-write tokens, output tokens, model calls or wall time (default: cost with prices, else tokens).")
    summary.add_argument("--max-groups", type=int, default=25, metavar="N", help="Show the N largest groups on the terminal (default: 25; 0 = all). --json always has all of them.")
    summary.add_argument("--prices", type=Path, help="Dated YAML price file; only used to rank runs by cost.")
    summary.add_argument("--json", type=Path, metavar="FILE", help="Also write the summary as JSON.")
    summary.add_argument("--input-format", choices=INPUT_FORMATS, default="auto", help="Trace format (default: auto-detect each file).")
    summary.add_argument("--hash-labels", action="store_true", help="Replace project, model and entry-point names by stable hashes.")
    _add_selection(summary)
    add_insight_arguments(summary)
    summary.add_argument("--no-insights", action="store_true", help="Skip the session insights (context pressure, cache lifetime, session start, sub-agents, tool results, waits). They need a second pass over each transcript.")
    demo = commands.add_parser("demo", help="Generate deterministic offline fixtures and three calibrated comparison reports.")
    demo.add_argument("--out", type=Path, default=Path("demo-output"), help="New or empty demo directory (default: demo-output).")
    demo.add_argument("--show-labels", action="store_true", help="Show the demo's fictional task/model/tool names.")
    return parser


def _add_selection(parser: argparse.ArgumentParser) -> None:
    """Filters that pick comparable runs. They apply to agent transcripts, and to both sides alike."""
    parser.add_argument("--project", action="append", default=[], metavar="TEXT", help="Keep runs whose project folder name contains TEXT (case-insensitive; repeat for several).")
    parser.add_argument("--model", action="append", default=[], metavar="TEXT", help="Keep runs whose most-used model name contains TEXT.")
    parser.add_argument("--entrypoint", action="append", default=[], metavar="NAME", help="Keep runs started from this entry point as the transcript records it (for example cli, sdk-cli, claude-vscode).")
    parser.add_argument("--min-calls", type=int, metavar="N", help="Keep runs with at least N model calls.")
    parser.add_argument("--max-calls", type=int, metavar="N", help="Keep runs with at most N model calls.")
    parser.add_argument("--sample", type=int, metavar="N", help="Keep a seeded random sample of N runs per side. The sample size and seed are printed and written to the result.")
    parser.add_argument("--seed", type=int, default=0, metavar="S", help="Seed for --sample (default: 0).")


def _filters(args: argparse.Namespace, since: str | None, until: str | None) -> Filters:
    return Filters(since=parse_day(since, "A start date") if since else None,
                   until=parse_day(until, "An end date") if until else None,
                   projects=tuple(args.project), models=tuple(args.model), entrypoints=tuple(args.entrypoint),
                   min_calls=args.min_calls, max_calls=args.max_calls, sample=args.sample, seed=args.seed)


def _progress(label: str):
    def show(done: int, total: int) -> None:
        print(f"{label}: read {done:,} of {total:,} files", file=sys.stderr, flush=True)
    return show


def _load_side(label: str, paths: list[Path], filters: Filters, args: argparse.Namespace, prices,
               insights: InsightOptions | None = None):
    """One side of a comparison. Agent transcripts stream; other trace exports load as before."""
    if looks_like_transcripts(paths, args.input_format):
        scan = scan_side(paths, filters=filters, input_format=args.input_format, task_id=args.task_id,
                         prices=prices, on_progress=_progress(label), insights=insights)
        observed = Observed(Measurement(runs=[row.run for row in scan.rows]), len(scan.fingerprints), scan.spans, 0,
                            tuple(scan.fingerprints), selection=scan.selection(),
                            unusable_share_exceeded=scan.too_many_unusable)
        return observed, True
    if filters != Filters():
        raise InputError("Dates, project, model, entry-point, call-count filters and --sample apply to agent transcripts only.")
    return load_dataset(paths, task_id=args.task_id, input_format=args.input_format), False


def _summary(args: argparse.Namespace) -> int:
    prices = load_prices(args.prices)
    insights = None if args.no_insights else options_from_args(args, top=min(args.top, 5))
    scan = scan_side(args.paths, filters=_filters(args, args.since, args.until), input_format=args.input_format,
                     prices=prices, on_progress=_progress("summary"), insights=insights)
    report = summarise(scan, by=args.by, top=args.top, rank_by=args.rank_by, show_labels=not args.hash_labels,
                       priced=prices is not None)
    print(render_summary(report, max_groups=args.max_groups), end="")
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(report, indent=2, ensure_ascii=True, allow_nan=False) + "\n", encoding="utf-8")
    return 0


def _protect_inputs(out: Path, inputs: list[Path]) -> None:
    root = out.resolve()
    targets = {root / "result.json", root / "report.html"}
    for path in inputs:
        source = path.resolve()
        if source in targets or (source.is_dir() and root.is_relative_to(source)):
            raise InputError("Keep report output separate from input files and input directories.")


def main(argv: list[str] | None = None) -> int:
    try:
        args = _parser().parse_args(argv)
        if args.command == "demo":
            summaries, regressed = run_demo(args.out, show_labels=args.show_labels)
            print("Offline demo: synthetic runs and fictional prices; no API calls.")
            print("Case        Functional checks   Cost verdict     Compare exit")
            for case in summaries:
                print(f"{case['case']:<12}{'PASS':<20}{case['actual_verdict']:<17}{case['comparison_exit_code']}")
            print("Demo calibration: PASS. Demo exits 0 because all expected outcomes matched.\n")
            print(render_terminal(regressed), end="")
            return 0
        if args.command == "summary":
            return _summary(args)
        for name in (args.task_attribute, args.retry_attribute, args.attempt_attribute):
            if not name or len(name) > 256 or not name.isprintable():
                raise InputError("Attribute selectors must be printable strings of 1 to 256 characters.")
        _protect_inputs(args.out, args.baseline + args.candidate + [p for p in (args.prices, args.policy) if p is not None])
        prices, policy = load_prices(args.prices), load_policy(args.policy)
        if args.allow_single_sample:
            policy = replace(policy, allow_single_sample=True)
        if args.task_id is not None and (not args.task_id.strip() or len(args.task_id) > 256 or not args.task_id.isprintable()):
            raise InputError("The task name must be a printable string of 1 to 256 characters.")
        # The session insights cost a second pass, so compare runs them only when a budget names one of their measurements.
        insights = options_from_args(args) if any(m in policy.limits for m in TRANSCRIPT_METRICS) else None
        baseline, base_transcripts = _load_side("baseline", args.baseline, _filters(args, args.baseline_since, args.baseline_until), args, prices, insights)
        candidate, cand_transcripts = _load_side("candidate", args.candidate, _filters(args, args.candidate_since, args.candidate_until), args, prices, insights)
        # Transcripts are the user's own files, so their names are readable unless --hash-labels is given.
        show = (args.show_labels or (base_transcripts and cand_transcripts)) and not args.hash_labels
        result = compare(baseline, candidate, prices=prices, policy=policy,
                         task_attribute=args.task_attribute, retry_attribute=args.retry_attribute,
                         attempt_attribute=args.attempt_attribute, show_labels=show)
        write_reports(result, args.out, overwrite=args.overwrite)
        print(render_terminal(result), end="")
        return result["exit_code"]
    except InputError as exc:
        print(f"agentcostwitness: {exc}", file=sys.stderr)
        return 64
    except (OSError, UnicodeError):
        print("agentcostwitness: Cannot read or write the requested files.", file=sys.stderr)
        return 64

