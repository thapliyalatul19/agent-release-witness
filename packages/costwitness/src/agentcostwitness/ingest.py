# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Bounded import of OTLP and Python SDK Console trace JSON.

The OTLP framing and strict scalar decoding build on the portfolio's Agent
Incident Forensics parser. Dataset handling, Console spans, and duplicate
fingerprints are normalized here. Structured payloads are discarded. Scalar
attributes remain internal for configurable identity/usage selection and must
never be serialized into reports.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator, Sequence

from agent_release_witness.traces import (TRANSCRIPT_FORMATS, TraceFormatError, detect_format,
                                          is_companion_file, read_run_file, resolve_format, to_otlp)

from .model import Dataset, InputError, Span

MAX_FILE_BYTES = 32 * 1024 * 1024
MAX_TOTAL_BYTES = 128 * 1024 * 1024
MAX_FILES = 256
MAX_SPANS = 100_000
_SUFFIXES = {".json", ".jsonl", ".ndjson"}
_KINDS = ("UNSPECIFIED", "INTERNAL", "SERVER", "CLIENT", "PRODUCER", "CONSUMER")
_STATUSES = ("UNSET", "OK", "ERROR")
_HEX = re.compile(r"[0-9a-fA-F]+\Z")
_DIGITS = re.compile(r"[0-9]{1,20}\Z")
_SIGNED = re.compile(r"-?[0-9]{1,20}\Z")
_SPACE = re.compile(r"[ \t\r\n]*")
_ISO = re.compile(
    r"([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})"
    r"(?:\.([0-9]{1,9}))?(Z|[+-][0-9]{2}:[0-9]{2})\Z"
)
_MISSING = object()
DEFAULT_TASK_ID = "transcript-task"
INPUT_FORMATS = ("auto", "otlp", "claude-code", "claude-code-otel", "codex")


def _object(value: Any) -> dict:
    if not isinstance(value, dict):
        raise InputError("Expected a JSON object in the trace export.")
    return value


def _array(value: Any) -> list:
    if not isinstance(value, list):
        raise InputError("Expected a JSON array in the trace export.")
    return value


def _text(value: Any) -> str:
    if not isinstance(value, str):
        raise InputError("Expected a text value in the trace export.")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise InputError("Trace export contains invalid Unicode text.") from None
    return value


def _integer(value: Any, *, signed: bool = False, bits: int = 64) -> int:
    pattern = _SIGNED if signed else _DIGITS
    if isinstance(value, str) and pattern.fullmatch(value):
        value = int(value)
    lower, upper = (-(2 ** (bits - 1)), 2 ** (bits - 1)) if signed else (0, 2**bits)
    if type(value) is not int or not lower <= value < upper:
        raise InputError("Trace export contains an invalid integer value.")
    return value


def _identifier(value: Any, width: int, *, parent: bool = False) -> str | None:
    if parent and value in (None, ""):
        return None
    value = _text(value)
    if value.startswith(("0x", "0X")):
        value = value[2:]
    if len(value) != width or not _HEX.fullmatch(value):
        raise InputError("Trace export contains an invalid trace or span identifier.")
    if int(value, 16) == 0:
        if parent:
            return None
        raise InputError("Trace and span identifiers must be nonzero.")
    return value.lower()


def _choice(data: dict, names: tuple[str, ...], default: Any = _MISSING) -> Any:
    found = [key for key in names if key in data]
    if len(found) > 1:
        raise InputError("Trace export contains ambiguous field aliases.")
    return data[found[0]] if found else default


def _enum(value: Any, names: tuple[str, ...], prefixes: tuple[str, ...]) -> str:
    if type(value) is int and 0 <= value < len(names):
        return names[value]
    if isinstance(value, str):
        for prefix in prefixes:
            if value.startswith(prefix):
                value = value[len(prefix):]
                break
        if value in names:
            return value
    raise InputError("Trace export contains an invalid enum value.")


def _scalar(value: Any) -> str | int | float | bool | None:
    if isinstance(value, str):
        return _text(value)
    if value is None or type(value) is bool:
        return value
    if type(value) is int:
        return _integer(value, signed=True)
    if type(value) is float:
        if not math.isfinite(value):
            raise InputError("Trace export contains a non-finite number.")
        return value
    if isinstance(value, (dict, list)):
        # Presence remains visible, so structured values used for scalar metrics
        # cannot silently become absent fields or valid zero measurements.
        return None
    raise InputError("Trace export contains an unsupported attribute value.")


def _any_value(raw: Any) -> str | int | float | bool | None:
    value = _object(raw)
    if not value:
        return None
    if len(value) != 1:
        raise InputError("Trace export contains an ambiguous typed attribute.")
    kind, item = next(iter(value.items()))
    if kind == "stringValue":
        return _text(item)
    if kind == "intValue":
        return _integer(item, signed=True)
    if kind == "boolValue":
        if type(item) is not bool:
            raise InputError("Trace export contains an invalid boolean attribute.")
        return item
    if kind == "doubleValue":
        if type(item) not in (int, float):
            raise InputError("Trace export contains an invalid floating-point attribute.")
        try:
            result = float(item)
        except OverflowError:
            raise InputError("Trace export contains a non-finite number.") from None
        if not math.isfinite(result):
            raise InputError("Trace export contains a non-finite number.")
        return result
    if kind == "arrayValue":
        nested = _object(item)
        for entry in _array(nested.get("values", [])):
            _any_value(entry)
        return None
    if kind == "kvlistValue":
        nested = _object(item)
        _attributes(_array(nested.get("values", [])))
        return None
    if kind == "bytesValue":
        _text(item)
        return None
    raise InputError("Trace export contains an unsupported typed attribute.")


def _attributes(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return {_text(key): _scalar(value) for key, value in raw.items()}
    attributes: dict[str, Any] = {}
    for entry in _array(raw):
        field = _object(entry)
        key = _text(field.get("key"))
        if key in attributes:
            raise InputError("Trace export contains a repeated attribute key.")
        attributes[key] = _any_value(field.get("value", {}))
    return attributes


def _iso_nanoseconds(raw: Any) -> int:
    match = _ISO.fullmatch(_text(raw))
    if match is None:
        raise InputError("Console timestamps must be timezone-qualified ISO 8601 text.")
    year, month, day, hour, minute, second = (int(part) for part in match.groups()[:6])
    fraction, offset = match.groups()[6:]
    try:
        if offset == "Z":
            tz = timezone.utc
        else:
            offset_hours, offset_minutes = int(offset[1:3]), int(offset[4:6])
            if offset_hours > 23 or offset_minutes > 59:
                raise ValueError
            delta = timedelta(hours=offset_hours, minutes=offset_minutes)
            tz = timezone(delta if offset[0] == "+" else -delta)
        dt = datetime(year, month, day, hour, minute, second, tzinfo=tz)
        delta = dt - datetime(1970, 1, 1, tzinfo=timezone.utc)
        seconds = delta.days * 86_400 + delta.seconds
        result = seconds * 1_000_000_000 + int((fraction or "").ljust(9, "0"))
    except (ValueError, OverflowError):
        raise InputError("Trace export contains an invalid timestamp.") from None
    return _integer(result)


def _timestamp(data: dict, *, end: bool) -> int | None:
    names = (
        ("endTimeUnixNano", "end_time_unix_nano", "end_ns", "end_time")
        if end else
        ("startTimeUnixNano", "start_time_unix_nano", "start_ns", "start_time")
    )
    raw = _choice(data, names)
    if raw is _MISSING:
        return None
    if names[-1] in data:
        return _iso_nanoseconds(raw)
    return _integer(raw)


def _dropped(data: dict) -> bool:
    values = []
    for names in (
        ("droppedAttributesCount", "dropped_attributes_count"),
        ("droppedEventsCount", "dropped_events_count"),
        ("droppedLinksCount", "dropped_links_count"),
    ):
        raw = _choice(data, names)
        if raw is not _MISSING:
            values.append(_integer(raw, bits=32))
    return any(values)


def _status(data: dict) -> None:
    if "status" not in data:
        return
    status = _object(data["status"])
    code = _choice(status, ("code", "status_code"), 0)
    _enum(code, _STATUSES, ("STATUS_CODE_", "StatusCode."))
    if "description" in status:
        _text(status["description"])
    if "message" in status:
        _text(status["message"])


def _decode_span(raw: Any, resource: Any = _MISSING) -> tuple[Span, str]:
    data = _object(raw)
    context = _object(data["context"]) if "context" in data else None
    if context is not None:
        if any(key in data for key in ("traceId", "trace_id", "spanId", "span_id")):
            raise InputError("Trace export contains ambiguous span identity fields.")
        trace = _choice(context, ("trace_id", "traceId"))
        span_id = _choice(context, ("span_id", "spanId"))
    else:
        trace = _choice(data, ("traceId", "trace_id"))
        span_id = _choice(data, ("spanId", "span_id"))
    trace = _identifier(trace, 32)
    span_id = _identifier(span_id, 16)
    parent = _identifier(_choice(data, ("parentSpanId", "parent_id", "parent_span_id"), None),
                         16, parent=True)
    if "resource" in data:
        if resource is not _MISSING:
            raise InputError("Trace export contains ambiguous resource fields.")
        resource = data["resource"]
    resource = {} if resource is _MISSING else _object(resource)
    resource_attrs = _attributes(resource.get("attributes", {}))
    attrs = _attributes(data.get("attributes", {}))
    kind = _enum(data.get("kind", 0), _KINDS, ("SPAN_KIND_", "SpanKind."))
    start, end = _timestamp(data, end=False), _timestamp(data, end=True)
    if start is not None and end is not None and end < start:
        raise InputError("A span ends before it starts.")
    _status(data)
    span_dropped, resource_dropped = _dropped(data), _dropped(resource)
    dropped = span_dropped or resource_dropped
    span = Span(trace, span_id, parent, kind, attrs, resource_attrs, start, end, dropped)
    # Compare whole source span content, including ignored payloads, using only
    # a digest. An exporter replay is safe to deduplicate; conflicting records
    # with the same identity must not silently change the measured cohort.
    canonical = json.dumps({"span": data, "resource": resource}, sort_keys=True,
                           ensure_ascii=True, separators=(",", ":"), allow_nan=False)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return span, digest


def _decode_document(raw: Any) -> Iterator[tuple[Span, str]]:
    if isinstance(raw, list):
        for entry in raw:
            if isinstance(entry, list):
                raise InputError("Nested document arrays are not supported.")
            yield from _decode_document(entry)
        return
    data = _object(raw)
    if "resourceSpans" in data:
        if any(key in data for key in ("spans", "traceId", "trace_id", "context")):
            raise InputError("Trace export contains ambiguous envelopes.")
        for group in _array(data["resourceSpans"]):
            group = _object(group)
            resource = _object(group.get("resource", {}))
            # Validate even resources associated with an empty span batch.
            _attributes(resource.get("attributes", {}))
            _dropped(resource)
            scopes = _choice(group, ("scopeSpans", "instrumentationLibrarySpans"), [])
            for scope in _array(scopes):
                scope = _object(scope)
                for span in _array(scope.get("spans", [])):
                    yield _decode_span(span, resource)
        return
    if "spans" in data:
        if any(key in data for key in ("traceId", "trace_id", "context")):
            raise InputError("Trace export contains ambiguous envelopes.")
        resource = data.get("resource", _MISSING)
        if resource is not _MISSING:
            resource = _object(resource)
            _attributes(resource.get("attributes", {}))
            _dropped(resource)
        for span in _array(data["spans"]):
            yield _decode_span(span, resource)
        return
    if "context" in data or "traceId" in data or "trace_id" in data:
        yield _decode_span(data)
        return
    raise InputError("Expected an OTLP export, span envelope, or Console span.")


def _unique_object(pairs: list[tuple[str, Any]]) -> dict:
    result: dict = {}
    for key, value in pairs:
        if key in result:
            raise InputError("Trace export contains a repeated JSON object key.")
        result[key] = value
    return result


def _nonfinite(_: str) -> None:
    raise InputError("Trace export contains a non-finite number.")


def _finite_float(raw: str) -> float:
    value = float(raw)
    if not math.isfinite(value):
        _nonfinite(raw)
    return value


def _documents(raw: bytes) -> Iterator[Any]:
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise InputError("Trace exports must contain UTF-8 JSON.") from None
    decoder = json.JSONDecoder(object_pairs_hook=_unique_object,
                               parse_constant=_nonfinite, parse_float=_finite_float)
    position = _SPACE.match(text).end()
    if position == len(text):
        raise InputError("Trace export is empty.")
    while position < len(text):
        try:
            data, end = decoder.raw_decode(text, position)
        except json.JSONDecodeError:
            raise InputError("Trace export contains invalid JSON.") from None
        yield data
        position = _SPACE.match(text, end).end()
        if position < len(text) and "\n" not in text[end:position]:
            raise InputError("Consecutive JSON documents require a newline separator.")


def _walk_error(_: OSError) -> None:
    raise InputError("A trace input directory could not be read.")


def _files(paths: Sequence[Path]) -> list[Path]:
    result: list[Path] = []
    if not paths:
        raise InputError("At least one trace input file or directory is required.")
    for original in paths:
        path = Path(original)
        if path.is_file():
            result.append(path)
        elif path.is_dir():
            before = len(result)
            for directory, subdirs, filenames in os.walk(path, onerror=_walk_error, followlinks=False):
                subdirs.sort()
                for name in sorted(filenames):
                    candidate = Path(directory) / name
                    if (candidate.suffix.lower() in _SUFFIXES and candidate.is_file()
                            and not is_companion_file(candidate, path)):
                        result.append(candidate)
                        if len(result) > MAX_FILES:
                            raise InputError("Trace input exceeds the file-count limit.")
            if len(result) == before:
                raise InputError("A trace input directory contains no JSON trace files.")
        else:
            raise InputError("A trace input file or directory is unavailable.")
        if len(result) > MAX_FILES:
            raise InputError("Trace input exceeds the file-count limit.")
    return result


def _check_parents(spans: dict[tuple[str, str], Span]) -> None:
    checked: set[tuple[str, str]] = set()
    for start in spans:
        if start in checked:
            continue
        visiting: set[tuple[str, str]] = set()
        node = start
        while node in spans and node not in checked:
            if node in visiting:
                raise InputError("Trace export contains a cycle in parent span identifiers.")
            visiting.add(node)
            span = spans[node]
            if span.parent_id is None:
                break
            node = span.trace_id, span.parent_id
        checked.update(visiting)


def _transcript_format(path: Path, input_format: str) -> str | None:
    """The agent-transcript format of a file, or None for the OTLP / Console path."""
    try:
        wanted = resolve_format(input_format)
    except TraceFormatError as exc:
        raise InputError(str(exc)) from None
    if wanted == "otlp":
        return None
    if wanted is not None:
        return wanted
    found = detect_format(path).format
    return found if found in TRANSCRIPT_FORMATS else None


def _transcript_documents(path: Path, input_format: str, task_id: str) -> tuple[list[dict], tuple[str, ...]]:
    """Read one agent transcript into OTLP documents (one per run) and its file digests."""
    try:
        runs = read_run_file(path, format=input_format)
    except TraceFormatError as exc:
        raise InputError(str(exc)) from None
    digests: list[str] = []
    for run in runs:
        digests.extend(run.source_sha256)
    return [to_otlp(run, task_id) for run in runs], tuple(dict.fromkeys(digests))


def load_dataset(paths: Sequence[Path], *, task_id: str | None = None, input_format: str = "auto") -> Dataset:
    """Read a bounded collection of local traces without retaining source paths.

    Directories are searched recursively for JSON, JSONL, and NDJSON files;
    directory symlinks are not traversed. A named file may have any extension.
    Exact repeated span records are counted once. Each file's SHA-256 digest
    remains in ``fingerprints``, including repeated file content.
    Well-formed empty exports remain empty datasets for an inconclusive result.

    Agent transcripts are read too: Claude Code session transcripts (with their
    sub-agent files), Claude Code's OpenTelemetry export, and Codex rollouts. The
    format is detected per file; ``input_format`` can force one. Each transcript
    becomes one run, all assigned to ``task_id`` (default: one shared task, so
    repeated runs of the same task on each side line up).
    """
    spans: dict[tuple[str, str], Span] = {}
    signatures: dict[tuple[str, str], str] = {}
    fingerprints: list[str] = []
    duplicates = total_bytes = span_count = 0
    try:
        for path in _files(paths):
            transcript = _transcript_format(path, input_format)
            if transcript is not None:
                documents, digests = _transcript_documents(path, transcript, task_id or DEFAULT_TASK_ID)
                fingerprints.extend(digests)
            else:
                with path.open("rb") as stream:
                    raw = stream.read(MAX_FILE_BYTES + 1)
                if len(raw) > MAX_FILE_BYTES:
                    raise InputError("A trace input exceeds the per-file size limit.")
                total_bytes += len(raw)
                if total_bytes > MAX_TOTAL_BYTES:
                    raise InputError("Trace input exceeds the total size limit.")
                fingerprints.append(hashlib.sha256(raw).hexdigest())
                documents = _documents(raw)
            for document in documents:
                for span, signature in _decode_document(document):
                    span_count += 1
                    if span_count > MAX_SPANS:
                        raise InputError("Trace input exceeds the span-count limit.")
                    key = span.trace_id, span.span_id
                    if key in spans:
                        if signatures[key] != signature:
                            raise InputError("Conflicting records share a trace and span identifier.")
                        duplicates += 1
                    else:
                        spans[key] = span
                        signatures[key] = signature
        _check_parents(spans)
    except InputError:
        raise
    except OSError:
        raise InputError("A trace input file or directory could not be read.") from None
    except (RecursionError, OverflowError, ValueError, TypeError):
        raise InputError("Trace export has unsupported structure or values.") from None
    return Dataset(tuple(spans[key] for key in sorted(spans)), tuple(sorted(fingerprints)), duplicates)
