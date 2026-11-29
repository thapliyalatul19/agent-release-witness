# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Check two independently published trace exports using the source tree (or the installed package)."""

import argparse
from http.client import HTTPException
from collections import Counter
from contextlib import nullcontext
import json
from pathlib import Path
import re
import sys
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    if (root / "src").is_dir():
        sys.path.insert(0, str(root / "src"))

from incident_forensics.analysis import analyze
from incident_forensics.otlp import load_spans, parse_spans
from incident_forensics.cli import output_directory, report_files


CASES = (
    ("microsoft/agent-framework", 5804, "aspire-5804.json", "6be57f480e4f4538cb3726f305950638"),
    ("SigNoz/signoz", 3684, "signoz-3684.json", "de31b6a9e113dfc71bce0fb7b128f9b7"),
)
ASPIRE_IDS = {
    "8dd53400c067b312", "02272dc32aada4af", "369db56ce8239c46", "457e2c269f12daae",
    "9257fed0d615bf9f", "1ff16399041d7c4a", "dcdd5f6a3481f2ad", "400af98fb09a6147",
    "bfe69846cd3fea78", "161dada409dd1087",
}
MAX_ISSUE_BYTES = 2 * 1024 * 1024


class CheckError(ValueError):
    """Fixed diagnostic text suitable for display without including any issue content."""


def extract_export(body, trace_id):
    """Select the posted OTLP object, whether the surrounding Markdown uses inline or fenced code."""
    decoder = json.JSONDecoder()
    for candidate in re.finditer(r'\{\s*"resourceSpans"\s*:', body):
        try:
            document, end = decoder.raw_decode(body, candidate.start())
        except json.JSONDecodeError:
            continue
        batches = document["resourceSpans"]
        if not isinstance(batches, list):
            continue
        for batch in batches:
            if not isinstance(batch, dict):
                continue
            scopes = batch.get("scopeSpans", batch.get("instrumentationLibrarySpans", []))
            if not isinstance(scopes, list):
                continue
            for scope in scopes:
                if not isinstance(scope, dict) or not isinstance(scope.get("spans"), list):
                    continue
                if any(isinstance(s, dict) and s.get("traceId") == trace_id for s in scope["spans"]):
                    # Retain the source text so normal input validation sees the unchanged export.
                    return body[candidate.start():end].encode("utf-8")
    raise CheckError("the issue body has no OTLP export containing the expected trace ID")


def github_export(repo, issue, trace_id):
    request = Request(
        f"https://api.github.com/repos/{repo}/issues/{issue}",
        headers={"Accept": "application/vnd.github+json", "User-Agent": "agent-incident-forensics-public-check"},
    )
    with urlopen(request, timeout=20) as response:
        data = response.read(MAX_ISSUE_BYTES + 1)
    if len(data) > MAX_ISSUE_BYTES:
        raise CheckError("the issue response exceeds the size limit")
    item = json.loads(data)
    if not isinstance(item, dict) or not isinstance(item.get("body"), str):
        raise CheckError("the response is missing the issue body")
    return extract_export(item["body"], trace_id)


def verify(case, report):
    repo, issue, _, trace_id = case
    if (report["trace_id"] != trace_id or report["operations"]
            or report["mapping_state"] != "not_supplied" or report["labels_included"]):
        raise CheckError("unexpected trace identity, privacy mode or business outcome")
    rows = {row["span_id"]: row for row in report["timeline"]}
    if repo == "microsoft/agent-framework":
        categories = Counter(row["category"] for row in rows.values())
        if (set(rows) != ASPIRE_IDS or report["span_count"] != 10
                or categories != {"http": 4, "model": 3, "tool": 1, "other": 2}
                or rows["1ff16399041d7c4a"]["category"] != "tool"
                or rows["1ff16399041d7c4a"]["duration_ns"] != 10_331_000
                or report["duration_ns"] != 73_547_003_700 or report["findings"]):
            raise CheckError("unexpected span identities, categories, timing or findings")
        return f"{repo}#{issue}: 10 spans in 73.547 s, 3 model calls and 1 tool call; no retry or outcome asserted."
    span_id = "45bcba57999d5d39"
    findings = report["findings"]
    if (set(rows) != {span_id} or report["span_count"] != 1
            or rows[span_id]["category"] != "http" or rows[span_id]["status"] != "ERROR"
            or report["duration_ns"] != 2_363_800_000
            or Counter(f["code"] for f in findings) != {"span_error": 1, "exception_recorded": 1}
            or any(f["span_ids"] != [span_id] for f in findings)
            or next(f for f in findings if f["code"] == "exception_recorded")["event_indices"] != [0]):
        raise CheckError("unexpected span identity, timing, category or exception evidence")
    return f"{repo}#{issue}: 1 HTTP span in 2.364 s, recorded error status and exception; no outcome asserted."


def saved_report(path):
    """Read a saved report (``evidence.json``) if the file is one, else None."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict) and "timeline" in data and "resourceSpans" not in data:
        return data
    return None


def check_source(case, from_dir, stage):
    """Check one source. Returns a one-line result, or raises CheckError with a fixed message."""
    repo, issue, filename, trace_id = case
    if from_dir is None:
        try:
            spans = parse_spans(github_export(repo, issue, trace_id))
        except HTTPError as exc:
            raise CheckError(f"the issue could not be fetched (HTTP {exc.code}); it may have been moved, deleted or made private")
        except URLError:
            raise CheckError("the issue could not be fetched (no network, or GitHub is unreachable)")
        report = analyze(spans)
    else:
        path = from_dir / filename
        if not path.is_file():
            raise CheckError(f"{filename} is not in {from_dir}")
        report = saved_report(path)
        if report is None:
            report = analyze(load_spans(path))
    line = verify(case, report)
    if stage is not None:
        report_files(stage / Path(filename).stem, report)
    return line


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Verify fixed trace evidence in two public GitHub issues. By default, anonymously "
                    "retrieve the issue bodies in memory. No credentials required or trace files written. "
                    "Every source is checked on its own and its result printed; the exit code is 1 if any failed.",
    )
    parser.add_argument("--from-dir", type=Path, metavar="DIR", help=(
        "Work offline with files named aspire-5804.json and signoz-3684.json in DIR. Each file may be a "
        "raw OTLP export or a saved report (the evidence.json an analysis writes, as in examples/public-evidence)."
    ))
    parser.add_argument("--reports", type=Path, metavar="NEW_DIR",
                        help="Also save redacted HTML and JSON reports for the public cases.")
    args = parser.parse_args(argv)
    failed = 0
    try:
        with (output_directory(args.reports) if args.reports else nullcontext()) as stage:
            for case in CASES:
                repo, issue, filename, _ = case
                source = filename if args.from_dir is not None else f"GitHub issue {repo}#{issue}"
                try:
                    print(check_source(case, args.from_dir, stage))
                except CheckError as exc:
                    print(f"FAILED: {source}: {exc}.", file=sys.stderr)
                    failed += 1
                except (OSError, ValueError, HTTPException, RecursionError) as exc:
                    # Input-dependent exception text can contain parts of issue bodies.
                    print(f"FAILED: {source}: the data could not be read or checked ({type(exc).__name__}).", file=sys.stderr)
                    failed += 1
    except (OSError, ValueError) as exc:
        print(f"FAILED: output directory ({type(exc).__name__}).", file=sys.stderr)
        return 1
    if failed:
        print(f"{failed} of {len(CASES)} sources failed. Nothing was faked: a failed source is not checked.", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
