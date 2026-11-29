# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Helpers shared by the trace readers."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Iterator, List, Tuple

from .model import TraceFormatError

MAX_FILE_BYTES = 512 * 1024 * 1024


def read_jsonl(path: Path) -> Tuple[List[Tuple[int, dict]], str, int]:
    """Read a JSON Lines file: ``([(line_number, record)], sha256, unreadable_line_count)``.

    Only JSON objects are kept. A damaged line (for example a half-written last
    line) is counted, not fatal.
    """
    path = Path(path)
    try:
        size = path.stat().st_size
        if size > MAX_FILE_BYTES:
            raise TraceFormatError("A trace file exceeds the size limit of 512 MiB.")
        raw = path.read_bytes()
    except OSError:
        raise TraceFormatError("A trace file could not be read.") from None
    digest = hashlib.sha256(raw).hexdigest()
    records: List[Tuple[int, dict]] = []
    bad = 0
    for number, line in enumerate(raw.split(b"\n"), 1):
        line = line.strip()
        if not line:
            continue
        try:
            record = json.loads(line.decode("utf-8-sig"))
        except (ValueError, UnicodeDecodeError, RecursionError):
            bad += 1
            continue
        if isinstance(record, dict):
            records.append((number, record))
        else:
            bad += 1
    return records, digest, bad


def peek_records(path: Path, max_lines: int = 60, max_bytes: int = 256 * 1024) -> Iterator[Tuple[int, dict]]:
    """The first few JSON objects of a file, for format detection. Never raises on content.

    A file that is one pretty-printed JSON document (no JSON per line) is read whole when it is
    at most 32 MiB.
    """
    path = Path(path)
    try:
        with path.open("rb") as stream:
            head = stream.read(max_bytes)
    except OSError:
        return
    found = False
    for number, line in enumerate(head.split(bytes([10]))[:max_lines], 1):
        line = line.strip()
        if not line:
            continue
        try:
            record = json.loads(line.decode("utf-8-sig"))
        except (ValueError, UnicodeDecodeError, RecursionError):
            continue
        if isinstance(record, dict):
            found = True
            yield number, record
    if found:
        return
    try:
        if path.stat().st_size <= 32 * 1024 * 1024:
            data = json.loads(path.read_bytes().decode("utf-8-sig"))
            for item in (data if isinstance(data, list) else [data])[:max_lines]:
                if isinstance(item, dict):
                    yield 1, item
    except (OSError, ValueError, UnicodeDecodeError, RecursionError):
        return


def assign_tool_attempts(tools: list) -> None:
    """Number a repeat of the same tool right after its own failure as attempt 2, 3, ...

    This is the same rule the hand conversion used. It is a derived marker, not
    something the agent wrote down, and only tool calls get it.
    """
    last_failed, streak = None, 0
    for tool in sorted(tools, key=lambda t: (t.start_ns is None, t.start_ns or 0)):
        if tool.is_error is None:
            continue  # outcome unknown: no attempt number, and the streak is left alone
        name = tool.name
        streak = streak + 1 if (name is not None and name == last_failed) else 0
        tool.attempt = streak + 1
        if tool.is_error:
            last_failed = name
        elif name == last_failed:
            last_failed, streak = None, 0


def finish_interval(run, record_stamps=()) -> None:
    """Set the run's start and end from every timestamp on its calls and records."""
    stamps = list(record_stamps)
    for call in run.model_calls:
        stamps += [call.start_ns, call.end_ns]
    for tool in run.tool_calls:
        stamps += [tool.start_ns, tool.end_ns]
    stamps = [s for s in stamps if s is not None]
    if stamps:
        run.start_ns, run.end_ns = min(stamps), max(stamps)
