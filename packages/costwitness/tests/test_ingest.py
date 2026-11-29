# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Import contracts, ambiguous evidence, input bounds, and payload redaction."""

import hashlib
import json
from pathlib import Path

import pytest

from agentcostwitness import ingest
from agentcostwitness.model import InputError


TRACE = "A1" * 16
SPAN = "B2" * 8
CHILD = "C3" * 8


def otlp_span(**fields):
    return {
        "traceId": TRACE,
        "spanId": SPAN,
        "kind": 3,
        "startTimeUnixNano": "1700000000000000001",
        "endTimeUnixNano": "1700000000123456789",
        "attributes": [{"key": "gen_ai.usage.input_tokens", "value": {"intValue": "42"}}],
        **fields,
    }


def envelope(*spans, legacy=False, resource=None):
    return {"resourceSpans": [{
        "resource": resource if resource is not None else {"attributes": [
            {"key": "service.name", "value": {"stringValue": "test-agent"}},
            {"key": "gen_ai.usage.input_tokens", "value": {"intValue": "999"}},
        ]},
        ("instrumentationLibrarySpans" if legacy else "scopeSpans"): [{"spans": list(spans)}],
    }]}


def put(tmp_path, value, name="input.json"):
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(value if isinstance(value, bytes) else json.dumps(value).encode())
    return path


def load(tmp_path, value):
    return ingest.load_dataset([put(tmp_path, value)])


@pytest.mark.parametrize("legacy", [False, True])
def test_otlp_current_and_legacy_preserve_exact_timestamps_and_separate_resources(tmp_path, legacy):
    result = load(tmp_path, envelope(otlp_span(), legacy=legacy))
    assert len(result.spans) == 1
    span = result.spans[0]
    assert (span.trace_id, span.span_id, span.parent_id, span.kind) == (
        TRACE.lower(), SPAN.lower(), None, "CLIENT"
    )
    assert span.start_ns == 1700000000000000001
    assert span.end_ns == 1700000000123456789
    assert span.attrs == {"gen_ai.usage.input_tokens": 42}
    assert span.resource_attrs == {"service.name": "test-agent", "gen_ai.usage.input_tokens": 999}
    assert result.duplicates == 0


def test_console_export_iso_nanoseconds_offset_context_and_plain_attributes(tmp_path):
    result = load(tmp_path, {
        "name": "never-export-this-prompt",
        "context": {"trace_id": "0x" + TRACE, "span_id": "0x" + SPAN, "trace_state": "[]"},
        "parent_id": None,
        "kind": "SpanKind.CLIENT",
        "start_time": "2023-11-14T22:13:20.000000001Z",
        "end_time": "2023-11-14T15:13:20.123456789-07:00",
        "attributes": {"gen_ai.usage.input_tokens": 42, "gen_ai.request.model": "example-model"},
        "resource": {"attributes": {"service.name": "test-agent"}},
        "status": {"status_code": "UNSET"},
    })
    span = result.spans[0]
    assert span.trace_id == TRACE.lower()
    assert span.span_id == SPAN.lower()
    assert span.start_ns == 1700000000000000001
    assert span.end_ns == 1700000000123456789
    assert span.kind == "CLIENT"
    assert "never-export-this-prompt" not in repr(result)


@pytest.mark.parametrize("kind", [3, "CLIENT", "SPAN_KIND_CLIENT", "SpanKind.CLIENT"])
def test_flat_span_envelopes_and_enum_spellings(tmp_path, kind):
    result = load(tmp_path, {"spans": [{
        "trace_id": TRACE, "span_id": SPAN, "kind": kind,
        "start_ns": 8, "end_ns": "20", "parent_span_id": "00" * 8,
        "attributes": {"costwitness.task_id": "test-task"},
    }], "resource": {"attributes": {"service.name": "flat"}}})
    span = result.spans[0]
    assert span.kind == "CLIENT"
    assert span.parent_id is None
    assert (span.start_ns, span.end_ns) == (8, 20)
    assert span.resource_attrs == {"service.name": "flat"}


def test_flat_span_arrays_and_missing_timing_remain_unknown(tmp_path):
    spans = [{"trace_id": TRACE, "span_id": SPAN}, {"trace_id": TRACE, "span_id": CHILD}]
    result = load(tmp_path, spans)
    assert len(result.spans) == 2
    assert all(span.start_ns is None and span.end_ns is None for span in result.spans)


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_ndjson_multiline_batches_and_document_arrays(tmp_path, newline):
    one = envelope(otlp_span())
    two = envelope(otlp_span(spanId=CHILD, parentSpanId=SPAN))
    raw = (json.dumps(one, indent=2) + newline + json.dumps([two], indent=2)).encode()
    result = ingest.load_dataset([put(tmp_path, raw, "batch.ndjson")])
    assert len(result.spans) == 2
    assert result.spans[1].parent_id == SPAN.lower()


def test_directory_recursive_discovery_only_json_extensions(tmp_path):
    put(tmp_path, envelope(otlp_span()), "one.JSON")
    put(tmp_path, envelope(otlp_span(spanId=CHILD)), "nested/two.jsonl")
    put(tmp_path, b"not trace content", "ignored.txt")
    result = ingest.load_dataset([tmp_path])
    assert len(result.spans) == 2
    assert len(result.fingerprints) == 2


def test_named_file_can_have_another_extension_and_bom(tmp_path):
    raw = b"\xef\xbb\xbf" + json.dumps(envelope(otlp_span())).encode()
    result = ingest.load_dataset([put(tmp_path, raw, "export.trace")])
    assert result.fingerprints == (hashlib.sha256(raw).hexdigest(),)


def test_exact_duplicate_records_across_files_are_counted_once(tmp_path):
    raw = envelope(otlp_span())
    a = put(tmp_path, raw, "a.json")
    b = put(tmp_path, raw, "b.json")
    result = ingest.load_dataset([a, b])
    assert len(result.spans) == 1
    assert result.duplicates == 1
    assert len(result.fingerprints) == 2
    assert result.fingerprints[0] == result.fingerprints[1]


def test_duplicate_record_json_formatting_does_not_change_identity(tmp_path):
    data = envelope(otlp_span())
    first = put(tmp_path, json.dumps(data, indent=2).encode(), "a.json")
    second = put(tmp_path, json.dumps(data, sort_keys=True).encode(), "b.json")
    result = ingest.load_dataset([first, second])
    assert result.duplicates == 1


@pytest.mark.parametrize("change", [
    {"endTimeUnixNano": "1700000000123456790"},
    {"attributes": [{"key": "gen_ai.usage.input_tokens", "value": {"intValue": "43"}}]},
    {"name": "a-different-private-span-name"},
])
def test_conflicting_duplicate_records_are_rejected_even_for_ignored_fields(tmp_path, change):
    a = put(tmp_path, envelope(otlp_span()), "a.json")
    b = put(tmp_path, envelope(otlp_span(**change)), "b.json")
    with pytest.raises(InputError, match="Conflicting"):
        ingest.load_dataset([a, b])


def test_same_span_id_in_different_traces_is_not_duplicate(tmp_path):
    result = load(tmp_path, envelope(otlp_span(), otlp_span(traceId="D4" * 16)))
    assert len(result.spans) == 2
    assert result.duplicates == 0


@pytest.mark.parametrize("spans", [
    [otlp_span(parentSpanId=SPAN)],
    [otlp_span(parentSpanId=CHILD), otlp_span(spanId=CHILD, parentSpanId=SPAN)],
])
def test_parent_cycles_are_rejected(tmp_path, spans):
    with pytest.raises(InputError, match="cycle"):
        load(tmp_path, envelope(*spans))


def test_child_before_parent_and_absent_parent_are_importable(tmp_path):
    result = load(tmp_path, envelope(
        otlp_span(spanId=CHILD, parentSpanId=SPAN),
        otlp_span(parentSpanId="D4" * 8),
    ))
    assert len(result.spans) == 2
    assert result.spans[0].parent_id == "d4" * 8


def test_structured_values_are_removed_but_key_presence_survives(tmp_path):
    raw = envelope(otlp_span(attributes=[
        {"key": "plain", "value": {"stringValue": "ok"}},
        {"key": "int", "value": {"intValue": "-7"}},
        {"key": "bool", "value": {"boolValue": True}},
        {"key": "float", "value": {"doubleValue": 1.25}},
        {"key": "array", "value": {"arrayValue": {"values": [{"stringValue": "private-payload"}]}}},
        {"key": "map", "value": {"kvlistValue": {"values": [{
            "key": "secret", "value": {"stringValue": "private-payload"},
        }]}}},
        {"key": "empty", "value": {}},
        {"key": "bytes", "value": {"bytesValue": "cHJpdmF0ZQ=="}},
    ]))
    result = load(tmp_path, raw)
    assert result.spans[0].attrs == {
        "plain": "ok", "int": -7, "bool": True, "float": 1.25,
        "array": None, "map": None, "empty": None, "bytes": None,
    }
    assert "private-payload" not in repr(result)


def test_plain_structured_attributes_are_removed(tmp_path):
    result = load(tmp_path, {"trace_id": TRACE, "span_id": SPAN, "attributes": {
        "array": ["private-payload"], "map": {"secret": "private-payload"}, "null": None,
    }})
    assert result.spans[0].attrs == {"array": None, "map": None, "null": None}


@pytest.mark.parametrize("key", ["droppedAttributesCount", "droppedEventsCount", "droppedLinksCount"])
def test_dropped_data_is_preserved_as_a_coverage_flag(tmp_path, key):
    assert load(tmp_path, envelope(otlp_span(**{key: 1}))).spans[0].dropped


def test_dropped_resource_attributes_are_a_coverage_flag(tmp_path):
    assert load(tmp_path, envelope(otlp_span(), resource={"droppedAttributesCount": "2"})).spans[0].dropped


def test_console_dropped_span_does_not_hide_bad_resource_drop_count(tmp_path):
    with pytest.raises(InputError):
        load(tmp_path, {"trace_id": TRACE, "span_id": SPAN, "dropped_attributes_count": 1,
                        "resource": {"droppedAttributesCount": -1}})


def test_plain_attribute_integer_bounds_match_otlp(tmp_path):
    with pytest.raises(InputError):
        load(tmp_path, {"trace_id": TRACE, "span_id": SPAN,
                        "attributes": {"gen_ai.usage.input_tokens": 2**63}})


@pytest.mark.parametrize("fields", [
    {"traceId": "0" * 32}, {"spanId": "not-an-id"}, {"parentSpanId": False},
    {"startTimeUnixNano": -1}, {"endTimeUnixNano": 2**64},
    {"startTimeUnixNano": True}, {"endTimeUnixNano": 1.0},
    {"startTimeUnixNano": None}, {"endTimeUnixNano": "1.0"},
    {"endTimeUnixNano": "1"}, {"kind": False}, {"kind": "SpanKind.UNKNOWN"},
    {"kind": 6}, {"status": {"code": 3}}, {"status": None},
    {"attributes": None}, {"droppedAttributesCount": -1},
    {"trace_id": TRACE}, {"start_ns": 2}, {"parent_id": None, "parentSpanId": ""},
])
def test_malformed_present_fields_and_aliases_fail(tmp_path, fields):
    with pytest.raises(InputError):
        load(tmp_path, envelope(otlp_span(**fields)))


@pytest.mark.parametrize("value", [
    {"stringValue": 7}, {"boolValue": 1}, {"intValue": True},
    {"intValue": str(2**63)}, {"doubleValue": "NaN"}, {"doubleValue": "1.25"},
    {"stringValue": "a", "intValue": "2"}, {"unknownValue": 3},
    {"arrayValue": "invalid"}, {"kvlistValue": {"values": "invalid"}},
])
def test_invalid_otlp_typed_attributes_fail(tmp_path, value):
    with pytest.raises(InputError):
        load(tmp_path, envelope(otlp_span(attributes=[{"key": "test", "value": value}])))


def test_duplicate_attribute_keys_fail(tmp_path):
    attr = {"key": "test", "value": {"intValue": "1"}}
    with pytest.raises(InputError, match="repeated attribute"):
        load(tmp_path, envelope(otlp_span(attributes=[attr, attr])))


@pytest.mark.parametrize("raw", [
    b"", b" \r\n", b"{}", b"[[]]", b"null", b"7", b"\xff", b"{bad",
    b'{"resourceSpans":[],"resourceSpans":[]}',
    b'{"resourceSpans":NaN}', b'{"resourceSpans":Infinity}',
    b'{"resourceSpans":-Infinity}', b'{"resourceSpans":1e999}',
    b'{"resourceSpans":{}}',
    b'{"resourceSpans":[],"spans":[]}',
    b'{"spans":{}}', b'{"spans":[],"resource":null}',
])
def test_invalid_empty_and_nonfinite_documents_fail(tmp_path, raw):
    with pytest.raises(InputError):
        load(tmp_path, raw)


@pytest.mark.parametrize("document", [{"resourceSpans": []}, {"spans": []}, []])
def test_well_formed_empty_exports_preserve_no_data_for_an_inconclusive_report(tmp_path, document):
    result = load(tmp_path, document)
    assert result.spans == ()
    assert result.duplicates == 0
    assert len(result.fingerprints) == 1


def test_consecutive_documents_require_newline(tmp_path):
    value = json.dumps(envelope(otlp_span())).encode()
    with pytest.raises(InputError, match="newline"):
        load(tmp_path, value + b" " + value)


def test_both_scope_spellings_fail_even_when_empty(tmp_path):
    data = envelope(otlp_span())
    data["resourceSpans"][0]["instrumentationLibrarySpans"] = []
    with pytest.raises(InputError, match="aliases"):
        load(tmp_path, data)


@pytest.mark.parametrize("timestamp", [
    "2023-11-14T22:13:20", "2023-11-14T22:13:20.1234567891Z",
    "2023-02-30T22:13:20Z", "2023-11-14T22:13:20+00:60",
    "2023-11-14T22:13:20+24:00", "1969-12-31T23:59:59Z", None,
])
def test_bad_console_timestamp_never_falls_back_to_zero(tmp_path, timestamp):
    with pytest.raises(InputError):
        load(tmp_path, {"trace_id": TRACE, "span_id": SPAN, "start_time": timestamp})


def test_invalid_unicode_diagnostic_does_not_echo_values(tmp_path):
    raw = envelope(otlp_span(attributes=[{"key": "test", "value": {"stringValue": "\ud800"}}]))
    with pytest.raises(InputError, match="Unicode"):
        load(tmp_path, raw)


@pytest.mark.parametrize("mode", ["json", "attribute", "identifier", "missing"])
def test_errors_never_echo_private_content_or_paths(tmp_path, mode):
    secret = "private-content-never-echo-this"
    path = tmp_path / (secret + ".json")
    if mode == "json":
        path.write_bytes(('{"' + secret + '":').encode())
    elif mode == "attribute":
        put(tmp_path, envelope(otlp_span(attributes=[{"key": "x", "value": {"intValue": secret}}])), path.name)
    elif mode == "identifier":
        put(tmp_path, envelope(otlp_span(traceId=secret)), path.name)
    with pytest.raises(InputError) as caught:
        ingest.load_dataset([path])
    assert secret not in str(caught.value)
    assert str(tmp_path) not in str(caught.value)


def test_no_inputs_and_empty_directory_fail(tmp_path):
    with pytest.raises(InputError):
        ingest.load_dataset([])
    with pytest.raises(InputError):
        ingest.load_dataset([tmp_path])


@pytest.mark.parametrize("constant,limit,expected", [
    ("MAX_FILE_BYTES", 3, "per-file"),
    ("MAX_TOTAL_BYTES", 3, "total size"),
    ("MAX_FILES", 0, "file-count"),
    ("MAX_SPANS", 0, "span-count"),
])
def test_read_bounds_fail_closed(tmp_path, monkeypatch, constant, limit, expected):
    path = put(tmp_path, envelope(otlp_span()))
    monkeypatch.setattr(ingest, constant, limit)
    with pytest.raises(InputError, match=expected):
        ingest.load_dataset([path])


def test_duplicate_spans_still_count_toward_input_bound(tmp_path, monkeypatch):
    path = put(tmp_path, envelope(otlp_span(), otlp_span()))
    monkeypatch.setattr(ingest, "MAX_SPANS", 1)
    with pytest.raises(InputError, match="span-count"):
        ingest.load_dataset([path])


def test_deep_nesting_returns_safe_input_error(tmp_path):
    with pytest.raises(InputError):
        load(tmp_path, b"[" * 2000 + b"0" + b"]" * 2000)
