# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Read OTLP/JSON exports and Collector file-exporter JSON lines."""
from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

Scalar = str | bool | int | float | None
MAX_BYTES = 32 * 1024 * 1024
MAX_SPANS = 20_000
KINDS = ("UNSPECIFIED", "INTERNAL", "SERVER", "CLIENT", "PRODUCER", "CONSUMER")
STATUSES = ("UNSET", "OK", "ERROR")
_HEX_ID = re.compile(r"[0-9a-fA-F]+")
_DECIMAL = re.compile(r"-?[0-9]{1,20}")


@dataclass(frozen=True)
class Event:
    name: str
    attrs: dict[str, Scalar]
    time_ns: int


@dataclass(frozen=True)
class Span:
    trace_id: str
    span_id: str
    parent_id: str | None
    name: str
    service: str
    kind: str
    start_ns: int
    end_ns: int
    status: str
    attrs: dict[str, Scalar]
    events: tuple[Event, ...]
    source: str


def _object(value: object, where: str) -> dict:
    if not isinstance(value, dict):
        raise ValueError(f"{where}: expected an object")
    return value


def _array(value: object, where: str) -> list:
    if not isinstance(value, list):
        raise ValueError(f"{where}: expected an array")
    return value


def _string(value: object, where: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{where}: expected a string")
    # Escaped unpaired surrogate code points are not valid Unicode scalar values.
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError(f"{where}: invalid Unicode text") from None
    return value


def _integer(value: object, where: str, *, signed: bool) -> int:
    if isinstance(value, str) and _DECIMAL.fullmatch(value):
        value = int(value)
    lower, upper = (-(2**63), 2**63) if signed else (0, 2**64)
    if type(value) is not int or not lower <= value < upper:
        raise ValueError(f"{where}: invalid 64-bit integer")
    return value


def _identifier(value: object, length: int, where: str) -> str:
    if (not isinstance(value, str) or len(value) != length or
            not _HEX_ID.fullmatch(value) or int(value, 16) == 0):
        raise ValueError(f"{where}: expected a nonzero {length}-hex-digit ID")
    return value.lower()


def _enum(value: object, names: tuple[str, ...], where: str) -> str:
    if type(value) is not int or not 0 <= value < len(names):
        raise ValueError(f"{where}: unsupported OTLP enum number")
    return names[value]


def _attributes(raw: object, where: str) -> dict[str, Scalar]:
    """Keep scalar fields used by analysis; structured and opaque values stay local to the input."""
    attrs: dict[str, Scalar] = {}
    seen: set[str] = set()
    for index, item in enumerate(_array(raw, where)):
        path = f"{where}[{index}]"
        field = _object(item, path)
        key = _string(field.get("key"), path + ".key")
        if key in seen:
            raise ValueError(f"{path}: repeated attribute key")
        seen.add(key)
        # Preserve key presence so an unusable operation marker cannot disappear.
        attrs[key] = None
        value = _object(field.get("value", {}), path + ".value")
        if not value:
            continue
        if len(value) != 1:
            raise ValueError(f"{path}: ambiguous AnyValue")
        kind, scalar = next(iter(value.items()))
        if kind == "stringValue":
            attrs[key] = _string(scalar, path)
        elif kind == "boolValue":
            if type(scalar) is not bool:
                raise ValueError(f"{path}: invalid boolean attribute")
            attrs[key] = scalar
        elif kind == "intValue":
            attrs[key] = _integer(scalar, path, signed=True)
        elif kind == "doubleValue":
            if type(scalar) in (float, int):
                if not -sys.float_info.max <= scalar <= sys.float_info.max:
                    raise ValueError(f"{path}: double attribute out of range")
                attrs[key] = float(scalar)
            elif scalar not in ("NaN", "Infinity", "-Infinity"):
                raise ValueError(f"{path}: invalid double attribute")
    return attrs


def _span(raw: object, service: str, path: str) -> Span:
    data = _object(raw, path)
    trace_id = _identifier(data.get("traceId"), 32, path + ".traceId")
    span_id = _identifier(data.get("spanId"), 16, path + ".spanId")
    parent = data.get("parentSpanId", "")
    parent_id = None if parent in ("", "0" * 16) else _identifier(parent, 16, path + ".parentSpanId")
    start = _integer(data.get("startTimeUnixNano"), path + ".startTimeUnixNano", signed=False)
    end = _integer(data.get("endTimeUnixNano"), path + ".endTimeUnixNano", signed=False)
    if end < start:
        raise ValueError(f"{path}: span end precedes start")
    status = _object(data.get("status", {}), path + ".status")
    events = []
    for index, raw_event in enumerate(_array(data.get("events", []), path + ".events")):
        event_path = f"{path}.events[{index}]"
        event = _object(raw_event, event_path)
        events.append(Event(
            _string(event.get("name"), event_path + ".name"),
            _attributes(event.get("attributes", []), event_path + ".attributes"),
            _integer(event.get("timeUnixNano"), event_path + ".timeUnixNano", signed=False),
        ))
    return Span(trace_id, span_id, parent_id, _string(data.get("name", ""), path + ".name"), service,
                _enum(data.get("kind", 0), KINDS, path + ".kind"), start, end,
                _enum(status.get("code", 0), STATUSES, path + ".status.code"),
                _attributes(data.get("attributes", []), path + ".attributes"), tuple(events), path)


def _iter_batch(batch: object, number: int) -> Iterator[Span]:
    base = f"batch[{number}]"
    groups = _object(batch, base).get("resourceSpans")
    if groups is None:
        raise ValueError(f"{base}: expected an OTLP trace export with resourceSpans")
    for i, item in enumerate(_array(groups, base + ".resourceSpans")):
        path = f"{base}.resourceSpans[{i}]"
        group = _object(item, path)
        resource = _object(group.get("resource", {}), path + ".resource")
        service = _attributes(resource.get("attributes", []), path + ".resource.attributes").get("service.name", "")
        if not isinstance(service, str):
            raise ValueError(f"{path}: service.name must be text")
        scopes = "scopeSpans"
        if "instrumentationLibrarySpans" in group:
            if scopes in group:
                raise ValueError(f"{path}: both current and legacy scope fields are present")
            scopes = "instrumentationLibrarySpans"
        for j, raw_scope in enumerate(_array(group.get(scopes, []), f"{path}.{scopes}")):
            scope_path = f"{path}.{scopes}[{j}]"
            scope = _object(raw_scope, scope_path)
            for k, raw_span in enumerate(_array(scope.get("spans", []), scope_path + ".spans")):
                yield _span(raw_span, service, f"{scope_path}.spans[{k}]")


def _unique_object(pairs: list) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("repeated JSON object key")
    return result


def _invalid_number(_: str):
    raise ValueError("nonstandard JSON number")


def _batches(data: str) -> Iterator[object]:
    decoder = json.JSONDecoder(object_pairs_hook=_unique_object, parse_constant=_invalid_number)
    whitespace = re.compile(r"[ \t\r\n]*")
    pos = whitespace.match(data).end()
    while pos < len(data):
        try:
            batch, end = decoder.raw_decode(data, pos)
        except json.JSONDecodeError as error:
            raise ValueError(f"invalid JSON at line {error.lineno}, column {error.colno}") from None
        except RecursionError:
            raise ValueError("JSON nesting too deep") from None
        yield batch
        pos = whitespace.match(data, end).end()
        if pos < len(data) and "\n" not in data[end:pos]:
            raise ValueError("consecutive OTLP batches must be separated by a newline")


def _check_links(spans: list[Span]) -> None:
    """Ambiguous identities and parent cycles cannot support a defensible timeline."""
    parents = {}
    for span in spans:
        key = span.trace_id, span.span_id
        if key in parents:
            raise ValueError(f"{span.source}: duplicate span ID within trace")
        parents[key] = (span.trace_id, span.parent_id)
    checked = set()
    for start in parents:
        if start in checked:
            continue
        path = set()
        node = start
        while node in parents and node not in checked:
            if node in path:
                raise ValueError("cycle in trace parent span IDs")
            path.add(node)
            node = parents[node]
        checked.update(path)


def load_spans(path: Path) -> list[Span]:
    """Load one OTLP/JSON document or newline-separated batch documents, without merging traces."""
    with Path(path).open("rb") as stream:
        return parse_spans(stream.read(MAX_BYTES + 1))


def parse_spans(raw: bytes) -> list[Span]:
    """Decode an in-memory OTLP/JSON export with the same bounds and checks as file input."""
    if len(raw) > MAX_BYTES:
        raise ValueError(f"trace export exceeds {MAX_BYTES // (1024**2)} MiB limit")
    try:
        data = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("trace export must be UTF-8 OTLP JSON") from None
    spans: list[Span] = []
    for number, batch in enumerate(_batches(data)):
        for span in _iter_batch(batch, number):
            if len(spans) >= MAX_SPANS:
                raise ValueError(f"trace export exceeds {MAX_SPANS} spans")
            spans.append(span)
    if not spans:
        raise ValueError("export contains no spans")
    _check_links(spans)
    return spans
