# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Command-line entry points for incident analysis and regression export."""
import argparse
import json
import os
import sys
import tempfile
from collections import defaultdict
from contextlib import contextmanager
from pathlib import Path

from . import __version__
from .analysis import analyze, validate_mapping
from .demo import create_demo
from .otlp import load_spans
from .transcripts import INPUT_FORMATS, load_transcript_spans, transcript_format
from .report import count_label, duration, render_html, outcome_line


def cli_parser():
    cli = argparse.ArgumentParser(
        prog="incident-forensics",
        description="Investigate OpenTelemetry traces and export regression tests from Pydantic AI histories.",
    )
    cli.add_argument("--version", action="version", version=f"incident-forensics {__version__}")
    commands = cli.add_subparsers(dest="command", required=True)
    listing = commands.add_parser("list", help="List trace IDs, span counts and recorded errors.")
    listing.add_argument("input", type=Path, metavar="TRACE_FILE")
    listing.add_argument("--input-format", choices=INPUT_FORMATS, default="auto",
                         help="Trace format (default: auto-detect; Claude Code sessions, Claude Code OpenTelemetry exports and Codex rollouts are read as transcripts).")
    run = commands.add_parser("analyze", help="Write report.html and evidence.json for one trace.")
    run.add_argument("input", type=Path, metavar="TRACE_FILE",
                     help="An OTLP/JSON export, or an agent transcript: a Claude Code session .jsonl, a Claude Code OpenTelemetry export or a Codex rollout.")
    run.add_argument("--input-format", choices=INPUT_FORMATS, default="auto",
                     help="Trace format (default: auto-detect).")
    run.add_argument("--hide-labels", action="store_true",
                     help="For transcripts, hide tool and model names (they are shown by default).")
    run.add_argument("--trace-id", help="Select a trace from a multi-trace export.")
    run.add_argument("--mapping", type=Path, help="JSON field mapping for expected single-record operations.")
    run.add_argument("--show-labels", action="store_true", help="Include original service and span names.")
    run.add_argument("--hook-pattern", action="append", default=[], metavar="REGEX",
                     help="Transcripts: treat results matching REGEX as blocked by a hook (group 1 names the hook). Repeatable.")
    run.add_argument("--out", type=Path, help="New output directory (default: incident-report).")
    survey = commands.add_parser(
        "survey",
        help="Survey rejected tool calls, retries, hook cost and guard compliance over a folder of Claude Code session transcripts.",
        description="Stream every Claude Code session transcript under the given folders, classify each errored tool "
                    "result (blocked by a hook, permission denied, harness rule, user interrupt, the tool's own failure, "
                    "unknown) and measure what the agent did next. Result text is never printed.")
    survey.add_argument("input", nargs="+", type=Path, metavar="DIR_OR_FILE",
                        help="A folder of session transcripts (searched recursively, sub-agent files included) or one session file.")
    survey.add_argument("--since", metavar="DATE", help="First UTC day (YYYY-MM-DD) or an ISO date-time.")
    survey.add_argument("--until", metavar="DATE", help="Last UTC day, inclusive (YYYY-MM-DD), or an ISO date-time.")
    survey.add_argument("--project", action="append", default=[], metavar="TEXT",
                        help="Only project folders whose name contains TEXT (repeatable).")
    survey.add_argument("--exclude-project", action="append", default=[], metavar="TEXT",
                        help="Leave out project folders whose name contains TEXT (repeatable).")
    survey.add_argument("--no-subagents", action="store_true", help="Do not read sub-agent files.")
    survey.add_argument("--min-calls", type=int, default=30, metavar="N",
                        help="Minimum calls for the error-rate ranking (default 30).")
    survey.add_argument("--top", type=int, default=12, metavar="N", help="Rows in each ranking (default 12).")
    survey.add_argument("--include-excerpts", action="store_true",
                        help="Add redacted excerpts (paths, ids and numbers replaced) of results no rule could classify.")
    survey.add_argument("--hook-pattern", action="append", default=[], metavar="REGEX",
                        help="Treat results matching REGEX as blocked by a hook (group 1 names the hook). For hooks that "
                             "word their refusal in plain text and leave no record structure. Repeatable.")
    survey.add_argument("--hooks-config", type=Path, metavar="FILE",
                        help="The hooks configuration: a Claude Code settings file (its hooks block is read) or the block itself. "
                             "Only event, matcher and the program or script name of each command are read, never a command line. "
                             "Adds dead matchers and configured hooks with no recorded run.")
    survey.add_argument("--hook-median-s", type=float, default=1.0, metavar="SECONDS",
                        help="Report a per-call hook (pre or post tool) whose median run time is over SECONDS (default 1).")
    survey.add_argument("--hook-repeat-min", type=int, default=3, metavar="N",
                        help="Report a hook that crashed with the same error at least N times (default 3).")
    survey.add_argument("--json", type=Path, metavar="FILE", help="Write the full result as JSON.")
    survey.add_argument("--md", type=Path, metavar="FILE", help="Write a Markdown report.")
    survey.add_argument("--html", type=Path, metavar="FILE", help="Write a self-contained HTML report.")
    demo = commands.add_parser("demo", help="Run the SQLite ticket scenario and generate three reports.")
    demo.add_argument("--out", type=Path, help="New output directory (default: incident-forensics-demo).")
    export = commands.add_parser(
        "export-test",
        help="Generate a pytest case from a saved, single-run Pydantic AI message history.",
        description="Generate a local fixture and pytest from sanitized Pydantic AI messages. "
                    "Supply a target that runs your agent with isolated test dependencies.",
    )
    export.add_argument("history", type=Path, metavar="HISTORY_JSON",
                        help="Native Pydantic AI message array containing model replies.")
    export.add_argument("--target", required=True, metavar="MODULE:FUNCTION",
                        help="Importable run_case(model, prompt) function in your test project.")
    expectation = export.add_mutually_exclusive_group(required=True)
    expectation.add_argument("--assertion", metavar="MODULE:FUNCTION",
                             help="Importable assert_case(result, requests) function.")
    expectation.add_argument("--expect-json", dest="expected_json", metavar="JSON",
                             help="Expected final output as a JSON literal (completed runs).")
    export.add_argument("--allow-request-boundary", action="store_true",
                        help="For interrupted histories ending in a request, let a custom assertion "
                             "inspect the next outbound request before it receives a response.")
    export.add_argument("--out", type=Path, metavar="DIR",
                        help="New output directory (default: regression_case).")
    return cli


def unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate key in mapping file")
        result[key] = value
    return result


def load_mapping(path):
    with path.open("rb") as handle:
        data = handle.read(65537)
    if len(data) > 65536:
        raise ValueError("Mapping exceeds 64 KiB")
    return validate_mapping(json.loads(data.decode("utf-8-sig"), object_pairs_hook=unique_pairs))


def trace_groups(path, input_format="auto"):
    groups = defaultdict(list)
    if transcript_format(path, input_format) is not None:
        spans = load_transcript_spans(path, input_format)
    else:
        spans = load_spans(path)
    for span in spans:
        groups[span.trace_id].append(span)
    return groups


def select_one(groups, requested):
    if not groups:
        raise ValueError("The export contains no spans")
    if requested is not None:
        trace_id = requested.lower()
        if trace_id not in groups:
            raise ValueError("Trace ID absent from export. Use 'list' to see available IDs.")
        return groups[trace_id]
    if len(groups) != 1:
        raise ValueError(f"The export has {len(groups)} traces. Use 'list', then select one with --trace-id.")
    return next(iter(groups.values()))


@contextmanager
def output_directory(target):
    """Keep partial multi-file reports outside their published location."""
    target.parent.mkdir(parents=True, exist_ok=True)
    if os.path.lexists(target):
        raise ValueError(f"Output path already exists: {target}. Choose a new directory with --out.")
    with tempfile.TemporaryDirectory(prefix=".incident-", dir=target.parent) as temporary:
        stage = Path(temporary) / "result"
        stage.mkdir()
        yield stage
        if os.path.lexists(target):
            raise ValueError(f"Output path appeared during analysis: {target}")
        stage.rename(target)


def report_files(directory, report):
    directory.mkdir(exist_ok=True)
    (directory / "evidence.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=True, allow_nan=False) + "\n", encoding="utf-8",
    )
    (directory / "report.html").write_text(render_html(report), encoding="utf-8")


def default_output(stem, suffix_separator="-"):
    target = Path(stem)
    index = 1
    while os.path.lexists(target):
        index += 1
        target = Path(f"{stem}{suffix_separator}{index}")
    return target


def run_demo(target):
    summaries = []
    with output_directory(target) as stage:
        paths = create_demo(stage)
        mapping = load_mapping(paths["mapping"])
        for case in ("duplicate", "client-only", "fixed"):
            spans = select_one(trace_groups(paths[case]), None)
            report = analyze(spans, mapping, show_labels=True)
            report["example_case"] = case
            report_files(stage / case, report)
            summaries.append(f"{case}: {outcome_line(report)} | {target / case / 'report.html'}")
    print("\n".join(summaries))


def compile_hook_patterns(patterns):
    import re

    out = []
    for text in patterns or []:
        try:
            out.append(re.compile(text, re.I))
        except re.error as exc:
            raise ValueError(f"--hook-pattern is not a valid regular expression: {exc}") from None
    return out


PROGRESS_EVERY_S = 10.0


def survey_progress():
    """Return (on_count, progress, finish) callbacks that write to stderr only, at most one line per 10 s."""
    import time
    state = {"total": 0, "start": time.monotonic(), "last": time.monotonic()}

    def say(text):
        print(text, file=sys.stderr, flush=True)

    def on_count(total):
        state["total"] = total
        state["start"] = state["last"] = time.monotonic()
        say(f"survey: found {total:,} file(s) to read")

    def progress(done):
        now = time.monotonic()
        if now - state["last"] >= PROGRESS_EVERY_S:
            state["last"] = now
            say(f"survey: read {done:,} of {state['total']:,} files ({now - state['start']:.0f} s)")

    def finish():
        say(f"survey: read {state['total']:,} of {state['total']:,} files ({time.monotonic() - state['start']:.0f} s)")

    return on_count, progress, finish


def run_survey(args):
    from agent_release_witness.traces.sections import to_html, to_markdown, to_text

    from .survey import build_survey, to_document

    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    entries = None
    if args.hooks_config is not None:
        from .hooks_report import read_hooks_config
        try:
            entries = read_hooks_config(json.loads(args.hooks_config.read_text(encoding="utf-8")))
        except OSError:
            raise ValueError("--hooks-config could not be read") from None
        except json.JSONDecodeError:
            raise ValueError("--hooks-config is not valid JSON") from None
    on_count, progress, finish = survey_progress()
    result = build_survey(args.input, since=args.since, until=args.until, projects=args.project,
                          exclude_projects=args.exclude_project, include_subagents=not args.no_subagents,
                          min_calls=args.min_calls, with_excerpts=args.include_excerpts, top=args.top,
                          hook_patterns=compile_hook_patterns(args.hook_pattern), hooks_config=entries,
                          hook_median_s=args.hook_median_s, hook_repeat_min=args.hook_repeat_min,
                          on_count=on_count, progress=progress)
    finish()
    document = to_document(result)
    sys.stdout.write(to_text(document))
    for target, text in ((args.json, json.dumps(result, indent=2, ensure_ascii=True, allow_nan=False) + "\n"),
                         (args.md, to_markdown(document)), (args.html, to_html(document))):
        if target is not None:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
    return 0


def main(argv=None):
    args = cli_parser().parse_args(argv)
    try:
        if args.command == "demo":
            run_demo(args.out or default_output("incident-forensics-demo"))
            return 0
        if args.command == "survey":
            return run_survey(args)
        if args.command == "export-test":
            from .regression import export_regression

            target_dir = args.out or default_output("regression_case", suffix_separator="_")
            export_regression(
                args.history, target=args.target, assertion=args.assertion,
                expected_json=args.expected_json, allow_request_boundary=args.allow_request_boundary,
                out=target_dir,
            )
            print(target_dir / "test_regression.py")
            print(target_dir / "replay.json")
            return 0
        groups = trace_groups(args.input, args.input_format)
        if args.command == "list":
            print("TRACE ID                          SPANS  ERROR STATUS  ELAPSED")
            for trace_id, spans in sorted(groups.items()):
                ns = max(s.end_ns for s in spans) - min(s.start_ns for s in spans)
                errors = sum(s.status == "ERROR" for s in spans)
                print(f"{trace_id}  {len(spans):5d}  {errors:12d}  {duration(ns)}")
            return 0
        spans = select_one(groups, args.trace_id)
        mapping = load_mapping(args.mapping) if args.mapping else None
        # A transcript is the user's own record, so its real tool names are shown unless hidden.
        labels = args.show_labels or (transcript_format(args.input, args.input_format) is not None
                                      and not args.hide_labels)
        from .transcript_review import build_review

        review = build_review(args.input, spans, show_labels=labels, hook_patterns=compile_hook_patterns(args.hook_pattern)) if transcript_format(args.input, args.input_format) is not None else None
        report = analyze(spans, mapping, show_labels=labels, review=review)
        target = args.out or default_output("incident-report")
        with output_directory(target) as stage:
            report_files(stage, report)
        totals = f"{count_label(report['span_count'], 'span')}, {count_label(len(report['findings']), 'finding')}"
        print(f"{outcome_line(report)}\n{totals}.")
        print(target / "report.html")
        print(target / "evidence.json")
        return 0
    except (ValueError, OSError, RecursionError) as exc:
        print(f"incident-forensics: {exc}", file=sys.stderr)
        return 2


