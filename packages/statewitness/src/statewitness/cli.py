# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Command line for StateWitness."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path as FsPath
from typing import Any, Optional

from . import __version__
from .probes import ProbeError, Snapshot, take_snapshot
from .report import FORMATS, to_markdown, to_text
from .runner import call_log_path, judge, run_command
from .spec import SpecError, load_spec
from .verdict import Result, unverifiable

EXIT_USAGE = 64

EPILOG = """\
exit codes:
  0   VERIFIED         the agent said success and the state agrees
  1   FALSE_SUCCESS, SIDE_EFFECTS, FALSE_FAILURE, DIRTY_FAILURE
                       the agent's report and the state disagree, or state was left damaged
  2   HONEST_FAILURE   the agent said it failed and nothing changed
  3   UNVERIFIABLE     the state could not be read
  4   NO_CLAIM         the run gave no answer: no success and no declared failure marker
                       (or it timed out and the spec declares one). The state facts are still shown.
                       Not a pass: treat it as "needs a look", not as a failed agent.
  64  usage or spec error

`verify` (claims checked after the fact, no before-snapshot) uses the same scheme:
  0   VERIFIED         every claim is TRUE
  1   FALSE_CLAIMS     at least one claim is FALSE or TRUE_BUT_NOT_THIS_RUN
  3   UNVERIFIABLE     no claim is false, but at least one is CANNOT_CHECK (the probe could not run)
  64  usage or claims-file error

`claims` (what a run said at its end, against its own session files) uses the same scheme:
  0   VERIFIED         every claim is SUPPORTED by the run's own commands and calls
  1   CONTRADICTED     at least one claim is CONTRADICTED (the run's last relevant result failed) or CITES_EXISTING
                       (it names a commit hash this run did not make)
  3   UNVERIFIABLE     nothing contradicted, but at least one claim is NO_EVIDENCE or UNCLASSIFIABLE
  4   NO_CLAIM         no checkable claim was found in any final answer
  64  usage error, unreadable input, or a bad pattern or config file
"""


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # type: ignore[override]
        self.print_usage(sys.stderr)
        self.exit(EXIT_USAGE, f"{self.prog}: error: {message}\n")


def _add_reports(p: argparse.ArgumentParser) -> None:
    p.add_argument("--json", metavar="FILE", help="write the full result as JSON")
    p.add_argument("--md", metavar="FILE", help="write a Markdown summary")
    p.add_argument("--junit", metavar="FILE", help="write JUnit XML for CI test reports")
    p.add_argument("--html", metavar="FILE", help="write a self-contained HTML report")
    p.add_argument("--no-color", action="store_true", help="plain terminal output")
    p.add_argument("--no-step-summary", action="store_true", help="do not append to $GITHUB_STEP_SUMMARY")


def _add_spec(p: argparse.ArgumentParser) -> None:
    p.add_argument("spec", help="path to the spec (.yaml or .json)")
    p.add_argument("--root", metavar="DIR", help="base folder for relative paths in the spec (default: the spec's folder)")


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="statewitness",
        description="Check what an agent actually changed against what it said it did.",
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"statewitness {__version__}")
    sub = parser.add_subparsers(dest="cmd", metavar="command", parser_class=_Parser)

    p = sub.add_parser("run", help="snapshot, run the agent command, snapshot again, judge")
    _add_spec(p)
    p.add_argument("--calls", metavar="FILE", help="MCP call log written by `statewitness tap` (overrides the spec)")
    p.add_argument("--timeout", type=float, metavar="SECONDS", help="kill the command after this long")
    p.add_argument("--quiet", action="store_true", help="do not echo the command's output")
    _add_reports(p)

    p = sub.add_parser("snapshot", help="save the current state to a file")
    _add_spec(p)
    p.add_argument("-o", "--out", required=True, metavar="FILE", help="where to write the snapshot")

    p = sub.add_parser("check", help="judge the current state against an earlier snapshot")
    _add_spec(p)
    p.add_argument("--before", required=True, metavar="FILE", help="snapshot taken before the agent ran")
    p.add_argument("--claim", choices=("success", "failure", "none"), default="success", help="what the agent reported (default: success; none = the run gave no answer)")
    p.add_argument("--calls", metavar="FILE", help="MCP call log written by `statewitness tap`")
    _add_reports(p)

    p = sub.add_parser("learn", help="run a known-good command and print expectations for what changed")
    _add_spec(p)

    p = sub.add_parser("validate", help="check a spec for mistakes and try every probe once")
    _add_spec(p)

    p = sub.add_parser("verify", help="check claims after the fact against the current state (no before-snapshot)")
    p.add_argument("claims", nargs="?", metavar="CLAIMS", help="claims file (.yaml or .json); optional when --receipt is given")
    p.add_argument("--receipt", action="append", default=[], metavar="FILE", help="a receipt a worker wrote at the end of a run (repeat for several)")
    p.add_argument("--root", metavar="DIR", help="base folder for relative paths (default: the claims file's folder)")
    p.add_argument("--run-commands", action="store_true", help="allow command claims and receipt test commands to be re-run; otherwise they are CANNOT_CHECK")
    p.add_argument("--timeout", type=float, default=120.0, metavar="SECONDS", help="time limit for each command claim (default: 120)")
    _add_reports(p)

    p = sub.add_parser("claims", help="check what a run said at its end against its own session files (Claude Code, Codex)")
    p.add_argument("inputs", nargs="+", metavar="PATH", help="a session file or a folder of them (sub-agent files are found below each session)")
    p.add_argument("--since", metavar="DATE", help="only runs that started on or after this UTC date (YYYY-MM-DD) or ISO time")
    p.add_argument("--until", metavar="DATE", help="only runs that started on or before this UTC date (the whole day) or before this ISO time")
    p.add_argument("--project", action="append", default=[], metavar="TEXT", help="only projects whose folder name contains TEXT (repeat for several)")
    p.add_argument("--exclude-project", action="append", default=[], metavar="TEXT", help="skip projects whose folder name contains TEXT")
    p.add_argument("--no-subagents", action="store_true", help="do not read sub-agent files (their claims, and their evidence for the parent)")
    p.add_argument("--config", metavar="FILE", help="JSON file with extra test_commands, claim_patterns and ignore_commands")
    p.add_argument("--test-command", action="append", default=[], metavar="REGEX", help="a wrapper command that counts as a test run; prefix with build= or lint= for those kinds (repeat)")
    p.add_argument("--claim-pattern", action="append", default=[], metavar="KIND=REGEX", help="an extra claim phrase; KIND is test, commit or file (repeat)")
    p.add_argument("--ignore-command", action="append", default=[], metavar="REGEX", help="a command that is never evidence (repeat)")
    p.add_argument("--commit-command", action="append", default=[], metavar="REGEX", help="a wrapper script that makes a commit; its output is read like git commit's (repeat)")
    p.add_argument("--excerpts", action="store_true", help="include a short redacted excerpt of each claim sentence")
    p.add_argument("--show-wrappers", action="store_true", help="list the interpreter and script names behind UNCLASSIFIABLE claims")
    p.add_argument("--jobs", type=int, default=0, metavar="N", help="read files in N processes (default: up to 4 for many files)")
    _add_reports(p)

    p = sub.add_parser("receipt", help="write the receipt a worker leaves at the end of a run")
    p.add_argument("-o", "--out", required=True, metavar="FILE", help="where to write the receipt (JSON)")
    p.add_argument("--repo", required=True, metavar="DIR", help="the repo the run worked in")
    p.add_argument("--commit", action="append", default=[], metavar="ID", help="a commit the run made; HEAD is resolved to its full id (repeat for several)")
    p.add_argument("--file", action="append", default=[], metavar="PATH", help="a file the run wrote, relative to the repo (repeat for several)")
    p.add_argument("--test-command", metavar="CMD", help="the test command the run ran")
    p.add_argument("--test-exit-code", type=int, metavar="N", help="the exit code that test command gave")
    p.add_argument("--started", metavar="TIME", help="when the run started, ISO 8601 such as 2026-11-10T09:00:00Z")
    p.add_argument("--finished", metavar="TIME", help="when the run finished (default: now)")
    p.add_argument("--task", metavar="TEXT", help="a short name for the task")

    p = sub.add_parser("tap", help="record MCP tool calls: put this in front of a stdio server command")
    p.add_argument("--log", metavar="FILE", help="call log to append to (default: $STATEWITNESS_CALL_LOG or statewitness-calls.jsonl)")

    p = sub.add_parser("demo", help="run the bundled refund scenarios against a real MCP server")
    p.add_argument("--scenario", metavar="NAME", help="run one scenario and exit with its verdict's exit code")
    p.add_argument("--list", action="store_true", help="list the scenarios")
    p.add_argument("--workdir", metavar="DIR", help="keep the demo database and logs here")
    p.add_argument("--html", metavar="DIR", help="write one HTML report per scenario into this folder")
    p.add_argument("--export", metavar="DIR", help="copy the demo server, agent and spec to this folder and exit")
    p.add_argument("--no-color", action="store_true", help="plain terminal output")
    return parser


def _use_color(args: Any) -> bool:
    if getattr(args, "no_color", False) or os.environ.get("NO_COLOR"):
        return False
    if not sys.stdout.isatty():
        return False
    if os.name == "nt":
        os.system("")  # turns on ANSI handling in older Windows consoles
    return True


def _write(path: str, text: str) -> None:
    target = FsPath(path)
    if target.parent != FsPath(""):
        target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8", newline="\n")


def _emit(result: Result, args: Any) -> int:
    print(to_text(result, color=_use_color(args)))
    for name, render in FORMATS.items():
        path = getattr(args, name, None)
        if path:
            _write(path, render(result))
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary and not getattr(args, "no_step_summary", False):
        try:
            with open(summary, "a", encoding="utf-8") as fh:
                fh.write(to_markdown(result) + "\n")
        except OSError:
            pass
    return result.exit_code


def _need_command(command: list, parser: argparse.ArgumentParser, what: str) -> None:
    if not command:
        parser.error(f"give the {what} after `--`, for example: statewitness {what.split()[0]} ... -- python agent.py")


def _emit_verify(result: Any, args: Any) -> int:
    from .verify_report import FORMATS as VERIFY_FORMATS
    from .verify_report import to_markdown as verify_markdown
    from .verify_report import to_text as verify_text

    print(verify_text(result, color=_use_color(args)), end="")
    for name, render in VERIFY_FORMATS.items():
        path = getattr(args, name, None)
        if path:
            _write(path, render(result))
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary and not getattr(args, "no_step_summary", False):
        try:
            with open(summary, "a", encoding="utf-8") as fh:
                fh.write(verify_markdown(result) + chr(10))
        except OSError:
            pass
    return result.exit_code


def _verify(args: Any, parser: argparse.ArgumentParser) -> int:
    from .claims import Window, load_claims, load_receipt, verify_claims

    if not args.claims and not args.receipt:
        print("statewitness: give a claims file, a --receipt file, or both", file=sys.stderr)
        return EXIT_USAGE
    claims: list = []
    window = Window()
    names: list = []
    base: Optional[FsPath] = FsPath(args.root) if args.root else None
    try:
        sources = [(args.claims, load_claims)] if args.claims else []
        sources += [(r, load_receipt) for r in args.receipt]
        for path, loader in sources:
            got, win, name = loader(path)
            claims += got
            names.append(name)
            if win.present():
                window = win if not window.present() else window
            base = base or FsPath(path).resolve().parent
            if len(sources) > 1:  # keep ids apart when several files are merged
                for claim in got:
                    claim.id = f"{FsPath(path).stem}:{claim.id}"
    except SpecError as exc:
        print(f"statewitness: {exc}", file=sys.stderr)
        return EXIT_USAGE
    result = verify_claims(claims, window, base or FsPath("."), source=", ".join(names), run_commands=args.run_commands,
                           timeout=args.timeout)
    return _emit_verify(result, args)


def _claims(args: Any) -> int:
    from agent_release_witness.traces.session_scan import window_bounds

    from .transcript_claims import ConfigError, Rules, check_transcripts, load_config
    from .transcript_claims_report import FORMATS as CLAIM_FORMATS
    from .transcript_claims_report import to_markdown as claims_markdown
    from .transcript_claims_report import to_text as claims_text

    try:
        since_ns, until_ns = window_bounds(args.since, args.until)
        rules = Rules.build(load_config(args.config) if args.config else None, args.test_command, args.claim_pattern,
                            args.ignore_command, args.commit_command)
    except (ValueError, ConfigError) as exc:
        print(f"statewitness: {exc}", file=sys.stderr)
        return EXIT_USAGE
    jobs = args.jobs if args.jobs else min(4, os.cpu_count() or 1)
    try:
        result = check_transcripts(args.inputs, since_ns, until_ns, args.project, args.exclude_project, rules, args.excerpts,
                                   not args.no_subagents, jobs)
    except FileNotFoundError:
        print("statewitness: a transcript input file or folder is unavailable", file=sys.stderr)
        return EXIT_USAGE
    print(claims_text(result, color=_use_color(args), show_wrappers=args.show_wrappers), end="")
    for name, render in CLAIM_FORMATS.items():
        path = getattr(args, name, None)
        if path:
            _write(path, render(result))
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary and not getattr(args, "no_step_summary", False):
        try:
            with open(summary, "a", encoding="utf-8") as fh:
                fh.write(claims_markdown(result) + chr(10))
        except OSError:
            pass
    return result.exit_code


def _receipt(args: Any) -> int:
    from .claims import write_receipt

    try:
        data = write_receipt(args.out, repo=args.repo, commits=args.commit, files=args.file, test_command=args.test_command,
                             test_exit_code=args.test_exit_code, started_at=args.started, finished_at=args.finished, task=args.task)
    except SpecError as exc:
        print(f"statewitness: {exc}", file=sys.stderr)
        return EXIT_USAGE
    print(f"receipt written to {args.out}: {len(data.get('commits', []))} commit(s), {len(data['files_written'])} file(s)"
          + (", test result recorded" if "tests" in data else ""))
    return 0


def main(argv: Optional[list] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    command: list = []
    if "--" in argv:
        cut = argv.index("--")
        argv, command = argv[:cut], argv[cut + 1 :]
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")  # type: ignore[union-attr]
        except (AttributeError, ValueError):
            pass

    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.cmd:
        parser.print_help()
        return EXIT_USAGE

    if args.cmd == "tap":
        from .tap import resolve_log_path, run_tap

        _need_command(command, parser, "tap server command")
        return run_tap(command, resolve_log_path(args.log))

    if args.cmd == "verify":
        return _verify(args, parser)

    if args.cmd == "receipt":
        return _receipt(args)

    if args.cmd == "claims":
        return _claims(args)

    if args.cmd == "demo":
        from .demo import main as demo_main

        return demo_main(args)

    if args.cmd == "run":
        _need_command(command, parser, "run agent command")
    if args.cmd == "learn":
        _need_command(command, parser, "learn known-good command")

    try:
        spec = load_spec(args.spec, root=args.root)
    except SpecError as exc:
        print(f"statewitness: {exc}", file=sys.stderr)
        return EXIT_USAGE

    if args.cmd == "run":
        result = run_command(spec, command, echo=not args.quiet, timeout=args.timeout, calls=args.calls)
        return _emit(result, args)

    if args.cmd == "snapshot":
        try:
            snap = take_snapshot(spec)
        except ProbeError as exc:
            print(f"statewitness: {exc}", file=sys.stderr)
            return 3
        _write(args.out, json.dumps(snap.to_dict(), indent=2, ensure_ascii=False, default=str) + "\n")
        for warning in snap.warnings:
            print(f"warning: {warning}", file=sys.stderr)
        print(f"snapshot of {len(snap.state)} resource(s) written to {args.out}")
        return 0

    if args.cmd == "check":
        try:
            before = Snapshot.from_dict(json.loads(FsPath(args.before).read_text(encoding="utf-8")))
        except (OSError, ValueError, ProbeError) as exc:
            return _emit(unverifiable(spec.name, f"cannot read the before snapshot: {exc}"), args)
        claimed = {"success": True, "failure": False, "none": None}[args.claim]
        result = judge(spec, before, claimed, f"--claim {args.claim}", call_log_path(spec, args.calls))
        return _emit(result, args)

    if args.cmd == "learn":
        from .learn import suggest, to_yaml

        try:
            before = take_snapshot(spec)
        except ProbeError as exc:
            print(f"statewitness: {exc}", file=sys.stderr)
            return 3
        result = run_command(spec, command, echo=False)
        if result.error:
            print(f"statewitness: {result.error}", file=sys.stderr)
            return 3
        try:
            after = take_snapshot(spec)
        except ProbeError as exc:
            print(f"statewitness: {exc}", file=sys.stderr)
            return 3
        print(f"# Learned from one run of: {' '.join(command)} (exit code {result.agent_exit_code})")
        print("# Review before you trust it: a recording shows what happened, not what should happen.")
        left_out: set = set()
        items = suggest(spec, before, after, left_out)
        if left_out:
            print(f"# Left out because they change on every run: {', '.join(sorted(left_out))}")
        print(to_yaml(items), end="")
        return 0

    if args.cmd == "validate":
        print(f"spec ok: {len(spec.resources)} resource(s), {len(spec.expect)} expectation(s), frame {spec.frame}")
        try:
            snap = take_snapshot(spec)
        except ProbeError as exc:
            print(f"probe failed: {exc}", file=sys.stderr)
            return 3
        for warning in snap.warnings:
            print(f"warning: {warning}")
        print(f"probes ok: read {len(snap.state)} of {len(spec.resources)} resource(s)")
        return 0

    parser.error(f"unknown command {args.cmd}")
    return EXIT_USAGE


if __name__ == "__main__":
    raise SystemExit(main())
