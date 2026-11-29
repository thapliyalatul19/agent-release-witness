# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Read agent transcripts (Claude Code sessions, Claude Code OpenTelemetry exports, Codex rollouts).

A transcript becomes one trace: a root span for the run, one span per model call
and one per tool call, with the tool's real name as the span name. A tool the
transcript marks as failed gets status ERROR, so the timeline and findings show
it. Each span's ``source`` is the transcript file name and line numbers.
"""

from dataclasses import replace
import json
from pathlib import Path

from agent_release_witness.traces import (SOURCE_ATTRIBUTE, TRANSCRIPT_FORMATS, TraceFormatError,
                                          detect_format, read_run_file, resolve_format, to_otlp)

from .otlp import parse_spans

INPUT_FORMATS = ("auto", "otlp", "claude-code", "claude-code-otel", "codex")


def transcript_format(path, input_format="auto"):
    """The transcript format of ``path``, or None when it is an ordinary OTLP export."""
    try:
        wanted = resolve_format(input_format)
    except TraceFormatError as exc:
        raise ValueError(str(exc)) from None
    if wanted == "otlp":
        return None
    if wanted is not None:
        return wanted
    found = detect_format(Path(path)).format
    return found if found in TRANSCRIPT_FORMATS else None


def load_transcript_spans(path, input_format="auto"):
    """Spans for every run in a transcript file. Raises ValueError with a plain message."""
    path = Path(path)
    try:
        runs = read_run_file(path, format=input_format)
    except TraceFormatError as exc:
        raise ValueError(str(exc)) from None
    spans = []
    for run in runs:
        if run.start_ns is None or run.end_ns is None:
            raise ValueError("The transcript has no usable timestamps, so no timeline can be built.")
        document = to_otlp(run)
        try:
            parsed = parse_spans(json.dumps(document).encode("utf-8"))
        except ValueError as exc:
            raise ValueError(f"The transcript could not be turned into a timeline: {exc}") from None
        for span in parsed:
            source = span.attrs.get(SOURCE_ATTRIBUTE)
            name = span.name
            if span.attrs.get("gen_ai.operation.name") == "execute_tool" and span.attrs.get("gen_ai.tool.name"):
                name = span.attrs["gen_ai.tool.name"]
            elif span.attrs.get("gen_ai.operation.name") == "chat":
                name = span.attrs.get("gen_ai.response.model") or "model call"
            spans.append(replace(span, name=name, source=source if isinstance(source, str) else path.name))
    return spans
