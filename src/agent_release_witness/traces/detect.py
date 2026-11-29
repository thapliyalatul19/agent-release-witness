# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Format detection and the one entry point that reads any supported trace."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, List, Optional

from . import claude_code, claude_otel, codex
from .common import peek_records
from .model import RunRecord, TraceFormatError

SESSION, OTEL, CODEX = claude_code.FORMAT, claude_otel.FORMAT, codex.FORMAT
TRANSCRIPT_FORMATS = (SESSION, OTEL, CODEX)
ALIASES = {"claude-code": SESSION, "claude": SESSION, "session": SESSION, "claude-code-session": SESSION,
           "claude-code-otel": OTEL, "claude-otel": OTEL, "codex": CODEX, "codex-rollout": CODEX}
SUFFIXES = {".json", ".jsonl", ".ndjson"}


@dataclass(frozen=True)
class Detection:
    format: str  # one of TRANSCRIPT_FORMATS, "otlp" (generic OTLP/Console JSON) or "unknown"
    version: Optional[str]  # the version field seen, "" when the format has one but it was empty/absent

    def describe(self) -> str:
        seen = self.version if self.version else "none"
        return f"detected: {self.format}; version field seen: {seen}"


def detect_format(path) -> Detection:
    """Look at the first records of a file and name its format and the version field seen."""
    records = list(peek_records(Path(path)))
    version = codex.looks_like_rollout(records)
    if version is not None:
        return Detection(CODEX, version)
    version = claude_code.looks_like_session(records)
    if version is not None:
        return Detection(SESSION, version)
    version = claude_otel.looks_like_otel(records)
    if version is not None:
        return Detection(OTEL, version)
    for _, record in records:
        if any(key in record for key in ("resourceSpans", "spans", "traceId", "trace_id", "context")):
            return Detection("otlp", "")
    return Detection("unknown", None)


def resolve_format(name: Optional[str]) -> Optional[str]:
    """Map a user-facing format name to a canonical one. None and ``auto`` mean detect."""
    if name in (None, "", "auto"):
        return None
    if name == "otlp":
        return "otlp"
    if name in ALIASES:
        return ALIASES[name]
    raise TraceFormatError("Unknown input format; choose one of: auto, otlp, claude-code, claude-code-otel, codex.")


def read_run_file(path, format: Optional[str] = None, include_subagents: bool = True) -> List[RunRecord]:
    """Read one trace file. ``format`` forces a reader; otherwise the format is detected."""
    path = Path(path)
    wanted = resolve_format(format)
    found = detect_format(path)
    if wanted in (None,) and found.format not in TRANSCRIPT_FORMATS:
        raise TraceFormatError(
            f"Not a supported agent transcript ({found.describe()}). Supported: "
            f"{', '.join(TRANSCRIPT_FORMATS)}.")
    chosen = wanted or found.format
    if chosen == "otlp":
        raise TraceFormatError(f"This reader does not handle generic OTLP files ({found.describe()}).")
    if found.format != chosen and found.format != "unknown":
        raise TraceFormatError(f"Expected {chosen} but the file is not that format ({found.describe()}).")
    try:
        if chosen == SESSION:
            return [claude_code.read_session(path, include_subagents=include_subagents)]
        if chosen == OTEL:
            return claude_otel.read_otel(path)
        return [codex.read_rollout(path)]
    except TraceFormatError as exc:
        raise TraceFormatError(f"{exc} ({found.describe()}).") from None


def is_companion_file(path: Path, root: Optional[Path] = None) -> bool:
    """True for files that belong to a Claude Code session folder and are read with the session itself.

    A session ``<id>.jsonl`` may sit beside a folder ``<id>/`` holding ``subagents/*.jsonl``,
    their ``*.meta.json`` files and ``tool-results`` output files. Reading those as runs
    of their own would double count the session.
    """
    path = Path(path)
    if path.name.endswith(".meta.json") and path.with_name(path.name[: -len(".meta.json")] + ".jsonl").exists():
        return True
    for parent in path.parents:
        if root is not None and parent == root.parent:
            break
        if parent.parent != parent and (parent.parent / (parent.name + ".jsonl")).is_file():
            return True
        if root is not None and parent == root:
            break
    return False


def iter_trace_files(paths: Iterable) -> List[Path]:
    """Expand files and folders (recursively) into trace files, skipping session companions."""
    found: List[Path] = []
    for original in paths:
        path = Path(original)
        if path.is_file():
            found.append(path)
        elif path.is_dir():
            for directory, subdirs, names in os.walk(path, followlinks=False):
                subdirs.sort()
                for name in sorted(names):
                    candidate = Path(directory) / name
                    if candidate.suffix.lower() in SUFFIXES and not is_companion_file(candidate, path):
                        found.append(candidate)
        else:
            raise TraceFormatError("A trace input file or folder is unavailable.")
    return found


def read_runs(paths, format: Optional[str] = None, include_subagents: bool = True) -> List[RunRecord]:
    """Read every trace file in the given files and folders into run records."""
    if isinstance(paths, (str, os.PathLike)):
        paths = [paths]
    runs: List[RunRecord] = []
    files = iter_trace_files(paths)
    if not files:
        raise TraceFormatError("No trace files were found.")
    for file in files:
        runs.extend(read_run_file(file, format=format, include_subagents=include_subagents))
    return runs
