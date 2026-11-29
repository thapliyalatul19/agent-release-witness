# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Command line: check, inspect, init, formats, demo."""

from __future__ import annotations

import argparse
import os
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import List, Optional

from . import __version__
from .gate import EXIT_USAGE, evaluate
from .model import EvidenceError
from .policy import PolicyError, load_policy
from .readers import KINDS, LABELS, load_evidence
from .report import to_html, to_json, to_junit, to_markdown, to_text

FORMAT_NOTES = {
    "statewitness": "a result written by `statewitness run --json`, `statewitness check --json` or `statewitness verify --json`",
    "grantwitness": "an audit written by `grantwitness audit --json`",
    "callwitness": "a report written by `callwitness check --json` (report version 1)",
    "incident-forensics": "the `evidence.json` written by `incident-forensics analyze`",
    "aiops-pack": "the `summary.json` written by the AIOps Incident-Agent Reliability Pack",
    "witness-result": "any JSON with schema_version, tool, verdict and a findings list",
    "junit": "JUnit XML from any test runner",
}


def _color(args: argparse.Namespace) -> bool:
    if getattr(args, "no_color", False) or os.environ.get("NO_COLOR"):
        return False
    return sys.stdout.isatty()


def _write(path: str, text: str) -> None:
    target = Path(path)
    if target.parent and not target.parent.exists():
        target.parent.mkdir(parents=True)
    target.write_bytes(text.encode("utf-8"))


def _out(text: str) -> None:
    try:
        sys.stdout.write(text)
    except UnicodeEncodeError:
        sys.stdout.write(text.encode("ascii", "replace").decode("ascii"))


def _now(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        day = date.fromisoformat(value)
    except ValueError:
        raise PolicyError(f"--today must be a date such as 2026-12-31, found {value!r}") from None
    return datetime(day.year, day.month, day.day, 12, 0, tzinfo=timezone.utc)


def _explain_policy_only(args: argparse.Namespace) -> None:
    """`check` takes one policy file. Say exactly what to do when evidence files are passed instead."""
    names = " ".join(args.extra)
    raise PolicyError(
        f"unexpected extra argument(s): {names}\n"
        "  `check` decides from ONE policy file. The policy names the evidence files under `files:`, with which are\n"
        "  required, how old they may be and what blocks. Evidence added on the command line would have no such rules.\n"
        "  To gate on result files you already have:\n"
        "    arw gate init FOLDER -o gatewitness.yaml    writes a starter policy from every .json and .xml evidence file in FOLDER\n"
        "    arw gate check gatewitness.yaml             applies it\n"
        "  To see how one evidence file is read:\n"
        "    arw gate inspect FILE [FILE ...]"
    )


def _check(args: argparse.Namespace) -> int:
    if args.extra:
        _explain_policy_only(args)
    try:
        policy = load_policy(args.policy)
    except PolicyError as error:
        try:
            evidence = load_evidence(args.policy)
        except EvidenceError:
            raise error from None
        folder = Path(args.policy).resolve().parent.as_posix()
        raise PolicyError(
            f"{args.policy} is a {LABELS[evidence.kind]} evidence file, not a policy.\n"
            "  `check` takes a policy that names evidence files. To make one from the files in its folder:\n"
            f"    arw gate init {folder} -o gatewitness.yaml\n"
            "    arw gate check gatewitness.yaml\n"
            f"  To see how this file is read: arw gate inspect {args.policy}"
        ) from None
    decision = evaluate(policy, root=args.root, now=_now(args.today))
    _out(to_text(decision, color=_color(args)))
    if args.json:
        _write(args.json, to_json(decision))
    if args.md:
        _write(args.md, to_markdown(decision))
    if args.html:
        _write(args.html, to_html(decision))
    if args.junit:
        _write(args.junit, to_junit(decision))
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary and not args.no_step_summary:
        with open(summary, "a", encoding="utf-8", newline="\n") as handle:
            handle.write(to_markdown(decision) + "\n")
    return decision.exit_code


def _inspect(args: argparse.Namespace) -> int:
    bad = 0
    for name in args.files:
        try:
            evidence = load_evidence(name)
        except EvidenceError as error:
            bad += 1
            _out(f"{name}\n  NOT USABLE: {error}\n\n")
            continue
        _out(f"{name}\n  written by  {LABELS[evidence.kind]} (kind: {evidence.kind})\n")
        _out(f"  its verdict {evidence.verdict}\n  usable      {'yes' if evidence.status == 'ok' else 'no, inconclusive'}\n")
        _out(f"  summary     {evidence.summary}\n")
        for finding in evidence.findings:
            subject = f" [{finding.subject}]" if finding.subject else ""
            _out(f"  {finding.severity:<7} {finding.code}{subject}: {finding.message}\n")
        _out("\n")
    return EXIT_USAGE if bad else 0


def _init(args: argparse.Namespace) -> int:
    folder = Path(args.folder)
    if not folder.is_dir():
        raise PolicyError(f"{folder} is not a folder")
    target = Path(args.out) if args.out else folder / "gatewitness.yaml"
    if target.exists() and not args.force:
        raise PolicyError(f"{target} exists. Pass --force to replace it.")
    base = target.resolve().parent
    found = {}
    for path in sorted(folder.rglob("*")):
        if path.suffix.lower() not in (".json", ".xml") or not path.is_file():
            continue
        try:
            evidence = load_evidence(path)
        except EvidenceError:
            continue
        if evidence.kind == "witness-result" and evidence.subject == "gatewitness":
            continue
        try:
            shown = path.resolve().relative_to(base).as_posix()
        except ValueError:
            shown = path.resolve().as_posix()
        found.setdefault(evidence.kind, []).append(shown)
    if not found:
        raise PolicyError(f"no evidence file GateWitness can read was found under {folder}")
    lines = [
        "# Written by `gatewitness init`. Paths are relative to this file.",
        "# Every check is required: a release with a missing file does not pass.",
        "release: my-agent 0.0.0",
        "fail_on: high",
        "checks:",
    ]
    for kind in KINDS:
        if kind not in found:
            continue
        lines.append(f"  - id: {kind}")
        lines.append(f"    kind: {kind}")
        lines.append("    files:")
        lines += [f"      - {name!r}".replace("'", '"') for name in found[kind]]
    lines += [
        "# waivers:",
        "#   - check: grantwitness",
        "#     code: UNUSED_GRANT",
        "#     subject: some_tool",
        "#     reason: why this is acceptable for now",
        "#     owner: who accepted it",
        "#     expires: 2099-01-31",
    ]
    _write(str(target), "\n".join(lines) + "\n")
    count = sum(len(v) for v in found.values())
    _out(f"Wrote {target} with {len(found)} checks over {count} files.\nRun: gatewitness check {target}\n")
    return 0


def _formats(args: argparse.Namespace) -> int:
    width = max(len(k) for k in KINDS)
    for kind in KINDS:
        _out(f"  {kind.ljust(width)}  {FORMAT_NOTES[kind]}\n")
    return 0


def _demo(args: argparse.Namespace) -> int:
    from .demo import RELEASES, run_release

    out = Path(args.out)
    color = _color(args)

    def paint(text: str, verdict: str) -> str:
        code = {"PASS": "32", "BLOCKED": "31", "INCOMPLETE": "33"}[verdict]
        return f"\033[{code}m{text}\033[0m" if color else text

    _out("Five releases of one agent, judged from result files that five tools really wrote.\n\n")
    _out("  release           verdict     exit  blocking  waived  no-evidence  expected\n")
    _out("  ----------------  ----------  ----  --------  ------  -----------  --------\n")
    wrong = 0
    stories = []
    for release in RELEASES:
        decision = run_release(release, out / release.name)
        blocking = sum(len(r.blocking) for r in decision.checks)
        waived = sum(len(r.waived) for r in decision.checks)
        gaps = sum(len(r.gaps) for r in decision.checks)
        match = decision.verdict == release.expected
        wrong += 0 if match else 1
        _out(
            f"  {release.name.ljust(16)}  {paint(decision.verdict.ljust(10), decision.verdict)}  {decision.exit_code:4d}  "
            f"{blocking:8d}  {waived:6d}  {gaps:11d}  {'yes' if match else 'NO'}\n"
        )
        stories.append(f"  {release.name}: {release.story}")
    _out("\n" + "\n".join(stories) + "\n\n")
    _out(f"{len(RELEASES) - wrong} of {len(RELEASES)} releases gave the expected verdict.\n")
    _out(f"files: {out.as_posix()}\n")
    _out(f"See one in full:  gatewitness check {(out / '2-broken' / 'gatewitness.yaml').as_posix()} --today 2026-11-18\n")
    return 0 if wrong == 0 else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gatewitness",
        description="One release decision from the evidence files your agent checks already write.",
    )
    parser.add_argument("--version", action="version", version=f"gatewitness {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("check", help="apply a policy to its evidence files and decide")
    p.add_argument("policy", help="path to the policy (.yaml or .json); it names the evidence files")
    p.add_argument("extra", nargs="*", help=argparse.SUPPRESS)
    p.add_argument("--root", metavar="DIR", help="base folder for relative paths in the policy (default: the policy's folder)")
    p.add_argument("--json", metavar="FILE", help="write the full decision as JSON")
    p.add_argument("--md", metavar="FILE", help="write a Markdown summary")
    p.add_argument("--html", metavar="FILE", help="write a self-contained HTML report")
    p.add_argument("--junit", metavar="FILE", help="write JUnit XML, one test case per check")
    p.add_argument("--today", metavar="DATE", help="decide as of this date (YYYY-MM-DD) instead of now")
    p.add_argument("--no-color", action="store_true", help="plain terminal output")
    p.add_argument("--no-step-summary", action="store_true", help="do not append to $GITHUB_STEP_SUMMARY")
    p.set_defaults(run=_check)

    p = sub.add_parser("inspect", help="show how GateWitness reads one or more evidence files")
    p.add_argument("files", nargs="+", help="evidence files")
    p.set_defaults(run=_inspect)

    p = sub.add_parser("init", help="write a starter policy from the evidence files in a folder")
    p.add_argument("folder", help="folder to search")
    p.add_argument("-o", "--out", metavar="FILE", help="where to write the policy (default: FOLDER/gatewitness.yaml)")
    p.add_argument("--force", action="store_true", help="replace an existing policy file")
    p.set_defaults(run=_init)

    p = sub.add_parser("formats", help="list the evidence formats GateWitness reads")
    p.set_defaults(run=_formats)

    p = sub.add_parser("demo", help="judge five bundled releases built from real result files")
    p.add_argument("--out", metavar="DIR", default="gatewitness-demo", help="where to write the release folders (default: gatewitness-demo)")
    p.add_argument("--no-color", action="store_true", help="plain terminal output")
    p.set_defaults(run=_demo)
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as stop:
        return 0 if stop.code in (0, None) else EXIT_USAGE
    try:
        return args.run(args)
    except PolicyError as error:
        sys.stderr.write(f"gatewitness: {error}\n")
        return EXIT_USAGE
    except OSError as error:
        sys.stderr.write(f"gatewitness: {error}\n")
        return EXIT_USAGE
