# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Readers for the traces real agents already write.

Supported: Claude Code session transcripts, Claude Code's own OpenTelemetry
export, and Codex CLI rollouts. Every reader returns the same neutral
:class:`RunRecord`; :func:`to_otlp` turns one into an OTLP/JSON document with
OpenTelemetry GenAI names, which is what the cost and forensics tools read.
"""

from .detect import (Detection, TRANSCRIPT_FORMATS, detect_format, is_companion_file,
                     iter_trace_files, read_run_file, read_runs, resolve_format)
from .model import ModelCall, Provenance, RunRecord, ToolCall, TraceFormatError
from .otlp_export import SOURCE_ATTRIBUTE, to_otlp

__all__ = [
    "Detection", "ModelCall", "Provenance", "RunRecord", "SOURCE_ATTRIBUTE", "ToolCall",
    "TRANSCRIPT_FORMATS", "TraceFormatError", "detect_format", "is_companion_file",
    "iter_trace_files", "read_run_file", "read_runs", "resolve_format", "to_otlp",
]
