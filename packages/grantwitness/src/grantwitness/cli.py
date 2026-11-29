# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Command line for GrantWitness."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Optional

from . import __version__
from .audit import AuditError, audit, suggest_policy
from .catalog import CatalogError, load_catalog
from .logs import LogError, read_logs
from .policy import PolicyError, load_policy
from .report import FORMATS, to_markdown, to_text

EXIT_USAGE = 64

EPILOG = """\
exit codes:
  0   PASS           every call was granted and inside its limits; no high finding
  1   FAIL           a high finding (with --strict: high or medium)
  2   INCONCLUSIVE   no calls were recorded; or a declared limit could not be checked; or a
                     source log is known to be incomplete (cut short, or records lost).
                     An older-format log, which cannot say, does not cause this.
  64  usage or input error
"""


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # type: ignore[override]
        self.print_usage(sys.stderr)
        self.exit(EXIT_USAGE, f"{self.prog}: error: {message}\n")


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="grantwitness",
        description="Compare the tools an agent holds with the tools it actually used.",
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"grantwitness {__version__}")
    sub = parser.add_subparsers(dest="cmd", metavar="command", parser_class=_Parser)

    p = sub.add_parser("audit", help="judge one or more call logs against the tool list and the policy")
    p.add_argument(
        "logs",
        nargs="+",
        metavar="LOG",
        help="call log file(s), a folder of them, or a wildcard: grantwitness or statewitness tap, raw JSON-RPC, CallWitness corpus",
    )
    p.add_argument("--catalog", metavar="FILE", help="saved tools/list result (overrides the tool list in the logs)")
    p.add_argument("--policy", metavar="FILE", help="allowlist, limits and risk overrides (.yaml or .json)")
    p.add_argument("--agent", metavar="NAME", help="name shown in the report (default: from the policy file)")
    p.add_argument("--strict", action="store_true", help="medium findings fail the gate too")
    p.add_argument("--redact", action="store_true", help="show the type of an argument value, never the value")
    p.add_argument("--suggest", metavar="FILE", help="write a minimal allowlist built from the calls")
    p.add_argument("--json", metavar="FILE", help="write the full result as JSON")
    p.add_argument("--md", metavar="FILE", help="write a Markdown summary")
    p.add_argument("--html", metavar="FILE", help="write a self-contained HTML report")
    p.add_argument("--no-color", action="store_true", help="plain terminal output")
    p.add_argument("--no-step-summary", action="store_true", help="do not append to $GITHUB_STEP_SUMMARY")
    p.add_argument("--format", choices=("auto", "calls", "claude-code"), default="auto",
                   help="input kind: call logs, or Claude Code session transcripts (default: detect)")
    p.add_argument("--since", metavar="DATE", help="transcripts: first UTC day (YYYY-MM-DD) or an ISO date-time")
    p.add_argument("--until", metavar="DATE", help="transcripts: last UTC day, inclusive, or an ISO date-time")
    p.add_argument("--project", action="append", default=[], metavar="TEXT",
                   help="transcripts: only project folders whose name contains TEXT (repeatable)")
    p.add_argument("--exclude-project", action="append", default=[], metavar="TEXT",
                   help="transcripts: leave out project folders whose name contains TEXT (repeatable)")
    p.add_argument("--no-subagents", action="store_true", help="transcripts: do not read sub-agent files")
    p.add_argument("--exempt-skill", action="append", default=[], metavar="NAME",
                   help="transcripts: a skill that is rare on purpose; never reported as unused (repeatable)")
    p.add_argument("--exempt-file", metavar="FILE",
                   help="transcripts: skills to exempt, one name per line (a # starts a comment) or a JSON list of names")
    p.add_argument("--refused-rate", type=float, default=0.9, metavar="SHARE",
                   help="transcripts: an agent type refused at least this share of its dispatches is reported as always refused (default 0.9)")
    p.add_argument("--refused-min", type=int, default=5, metavar="N",
                   help="transcripts: ...when it was dispatched at least N times (default 5)")

    p = sub.add_parser("snapshot", help="start an MCP stdio server, save its tool list, stop it")
    p.add_argument("-o", "--out", required=True, metavar="FILE", help="where to write the catalog")
    p.add_argument("--timeout", type=float, default=15.0, metavar="SECONDS", help="how long to wait for each reply (default 15)")
    p.add_argument("server", nargs=argparse.REMAINDER, metavar="-- COMMAND", help="the server command, after --")

    p = sub.add_parser("tap", help="record the tool list and every tool call of an MCP stdio server")
    p.add_argument("--log", metavar="FILE", help="call log to append to (default: $GRANTWITNESS_CALL_LOG or grantwitness-calls.jsonl)")
    p.add_argument("--no-arguments", action="store_true", help="record argument names only, never values")
    p.add_argument("server", nargs=argparse.REMAINDER, metavar="-- COMMAND", help="the server command, after --")

    p = sub.add_parser("demo", help="run the bundled demo: three audits of a scripted refund agent")
    p.add_argument("--dir", default="grantwitness-demo", metavar="DIR", help="where to write logs and reports")
    p.add_argument("--no-color", action="store_true", help="plain terminal output")
    return parser


def _color(args: argparse.Namespace) -> bool:
    return not args.no_color and sys.stdout.isatty() and "NO_COLOR" not in os.environ


def _server_command(args: argparse.Namespace, parser: argparse.ArgumentParser) -> list:
    command = list(args.server)
    if command and command[0] == "--":
        command = command[1:]
    if not command:
        parser.error(f"{args.cmd}: give the server command after --")
    return command


def _write(path: str, text: str) -> None:
    target = Path(path)
    if target.parent and not target.parent.exists():
        target.parent.mkdir(parents=True)
    target.write_bytes(text.encode("utf-8"))


def expand_logs(items: list) -> list:
    """A folder means every log in it. A wildcard is expanded here, because PowerShell and cmd do not."""
    import glob

    out: list = []
    for item in items:
        path = Path(item)
        if path.is_dir():
            found = sorted(p for p in path.iterdir() if p.suffix in (".jsonl", ".ndjson", ".json") and p.is_file())
            if not found:
                raise LogError(f"no .jsonl, .ndjson or .json file in {path}")
            out.extend(found)
        elif not path.exists() and any(ch in item for ch in "*?["):
            found = sorted(Path(p) for p in glob.glob(item))
            if not found:
                raise LogError(f"no call log matches {item}")
            out.extend(found)
        else:
            out.append(path)
    return out


def _looks_like_transcripts(items: list) -> bool:
    """True when the first trace file found under the inputs is a Claude Code session transcript."""
    from agent_release_witness.traces import detect_format
    from agent_release_witness.traces.session_scan import iter_session_paths

    try:
        for path in iter_session_paths(items):
            return detect_format(path).format == "claude-code-session"
    except (OSError, FileNotFoundError):
        return False
    return False


def _exempt_names(args: argparse.Namespace) -> list:
    """Skill names from ``--exempt-skill`` and ``--exempt-file`` (one per line, ``#`` comments, or a JSON list)."""
    names = [n.strip() for n in args.exempt_skill if n.strip()]
    if args.exempt_file:
        try:
            text = Path(args.exempt_file).read_text(encoding="utf-8")
        except OSError:
            raise LogError("--exempt-file could not be read") from None
        stripped = text.strip()
        if stripped.startswith("["):
            try:
                data = json.loads(stripped)
            except ValueError:
                raise LogError("--exempt-file looks like JSON but is not valid JSON") from None
            names += [n.strip() for n in data if isinstance(n, str) and n.strip()]
        else:
            for line in text.splitlines():
                line = line.split("#", 1)[0].strip()
                if line:
                    names.append(line)
    return names


def _cmd_sessions(args: argparse.Namespace) -> int:
    from agent_release_witness.traces.sections import to_html, to_markdown, to_text

    from .sessions import build_session_audit, to_document

    for flag in ("policy", "catalog", "suggest"):
        if getattr(args, flag):
            raise LogError(f"--{flag} applies to call logs, not to Claude Code transcripts (a transcript audit is a report, not a gate)")
    try:
        result = build_session_audit(args.logs, since=args.since, until=args.until, projects=args.project,
                                     exclude_projects=args.exclude_project, include_subagents=not args.no_subagents,
                                     exempt_skills=_exempt_names(args), refused_rate=args.refused_rate,
                                     refused_min=args.refused_min)
    except (ValueError, FileNotFoundError) as exc:
        raise LogError(str(exc)) from None
    document = to_document(result)
    sys.stdout.write(to_text(document))
    for target, render in ((args.json, lambda: json.dumps(result, indent=2, ensure_ascii=True, allow_nan=False) + chr(10)),
                           (args.md, lambda: to_markdown(document)), (args.html, lambda: to_html(document))):
        if target:
            _write(target, render())
    return 0 if result["sessions"]["with_tool_list"] else 2


def _cmd_audit(args: argparse.Namespace) -> int:
    transcripts = args.format == "claude-code" or (args.format == "auto" and _looks_like_transcripts(args.logs))
    if transcripts:
        return _cmd_sessions(args)
    if args.since or args.until or args.project or args.exclude_project or args.no_subagents or args.exempt_skill or args.exempt_file:
        raise LogError("--since, --until, --project, --exclude-project, --no-subagents, --exempt-skill and --exempt-file apply to Claude Code transcripts")
    data = read_logs(expand_logs(args.logs))
    policy = load_policy(args.policy) if args.policy else None
    warnings = [f"{count} record(s) in {source} could not be read and were skipped." for source, count in data.unreadable.items()]
    if args.catalog:
        catalog: Optional[dict] = {t["name"]: t for t in load_catalog(args.catalog)}
        source = f"catalog file {Path(args.catalog).name}"
    elif data.catalog:
        catalog, source = data.catalog, "the call logs"
        views = {names for _, names in data.catalog_views}
        if len(views) > 1:
            warnings.append("The tool list differs between logs. The audit uses every tool that any log offered.")
        missing = len(data.sources) - len(data.catalog_views)
        if missing:
            warnings.append(f"{missing} log(s) carry no tool list. The list comes from the other log(s).")
    else:
        catalog, source = None, "none (allowlist only)"
    report = audit(
        catalog,
        data.calls,
        policy,
        strict=args.strict,
        redact=args.redact,
        agent=args.agent or "",
        catalog_source=source,
        logs=len(data.sources),
        warnings=warnings,
        incomplete={source: data.completeness[source].reasons for source in data.incomplete},
    )
    sys.stdout.write(to_text(report, _color(args)))
    for name, render in FORMATS.items():
        if getattr(args, name):
            _write(getattr(args, name), render(report))
    if args.suggest:
        _write(args.suggest, suggest_policy(report))
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary and not args.no_step_summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(to_markdown(report) + "\n")
    return report.exit_code


def main(argv: Optional[list] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except (AttributeError, ValueError):
            pass
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.cmd:
        parser.print_help()
        return EXIT_USAGE
    try:
        if args.cmd == "audit":
            return _cmd_audit(args)
        if args.cmd == "snapshot":
            from .stdio import McpError, snapshot

            try:
                catalog = snapshot(_server_command(args, parser), args.timeout)
            except McpError as exc:
                sys.stderr.write(f"grantwitness snapshot: {exc}\n")
                return EXIT_USAGE
            _write(args.out, json.dumps(catalog, indent=2, ensure_ascii=False) + "\n")
            print(f"saved {len(catalog['tools'])} tool(s) to {args.out}")
            return 0
        if args.cmd == "tap":
            from .tap import resolve_log_path, run_tap

            return run_tap(_server_command(args, parser), resolve_log_path(args.log), not args.no_arguments)
        if args.cmd == "demo":
            from .demo import run_demo

            return run_demo(args.dir, _color(args))
    except (LogError, CatalogError, PolicyError, AuditError) as exc:
        sys.stderr.write(f"grantwitness: {exc}\n")
        return EXIT_USAGE
    return EXIT_USAGE
