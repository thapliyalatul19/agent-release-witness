# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from incident_forensics import otlp


FIXTURE = Path(__file__).resolve().parents[1] / "examples/upstream/otel-proto-trace.json"


def span(**fields):
    return {
        "traceId": "01" * 16,
        "spanId": "02" * 8,
        "startTimeUnixNano": "42",
        "endTimeUnixNano": "99",
        **fields,
    }


def batch(*spans):
    return {"resourceSpans": [{"scopeSpans": [{"spans": list(spans)}]}]}


class OTLPTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "input.json"

    def parse(self, *documents):
        self.path.write_text("\r\n".join(json.dumps(obj) for obj in documents), encoding="utf-8")
        return otlp.load_spans(self.path)

    def test_official_upstream_protocol_fixture(self):
        parsed, = otlp.load_spans(FIXTURE)
        self.assertEqual(parsed.trace_id, "5b8efff798038103d269b633813fc60c")
        self.assertEqual(parsed.span_id, "eee19b7ec3c1b174")
        self.assertEqual(parsed.parent_id, "eee19b7ec3c1b173")
        self.assertEqual(parsed.kind, "SERVER")
        self.assertEqual(parsed.status, "UNSET")
        self.assertEqual(parsed.service, "my.service")
        self.assertEqual(parsed.end_ns - parsed.start_ns, 1_000_000_000)
        self.assertEqual(parsed.attrs, {"my.span.attr": "some value"})

    def test_multiple_exports_multiple_traces_and_child_before_parent(self):
        child = span(parentSpanId="03" * 8)
        parent = span(spanId="03" * 8, parentSpanId="")
        second = span(traceId="04" * 16, parentSpanId="0" * 16)
        spans = self.parse(batch(child), batch(parent, second))
        self.assertEqual([s.parent_id for s in spans], ["03" * 8, None, None])
        self.assertEqual(len({s.trace_id for s in spans}), 2)
        self.assertEqual(spans[2].source, "batch[1].resourceSpans[0].scopeSpans[0].spans[1]")

    def test_legacy_scope_field_and_trace_event(self):
        doc = batch(span(startTimeUnixNano=40, status={"code": 2}, events=[{
            "name": "exception", "timeUnixNano": 52,
            "attributes": [{"key": "exception.type", "value": {"stringValue": "TimeoutError"}}],
        }]))
        res = doc["resourceSpans"][0]
        res["instrumentationLibrarySpans"] = res.pop("scopeSpans")
        got, = self.parse(doc)
        self.assertEqual(got.events, (otlp.Event("exception", {"exception.type": "TimeoutError"}, 52),))
        self.assertEqual(got.status, "ERROR")
        self.assertIn(".instrumentationLibrarySpans[0]", got.source)
        res["scopeSpans"] = []
        with self.assertRaisesRegex(ValueError, "both current and legacy"):
            self.parse(doc)

    def test_scalar_types_survive_and_structured_attributes_keep_only_presence(self):
        values = [{"intValue": "23"}, {"boolValue": True}, {"doubleValue": 2.5},
                  {"arrayValue": {"values": [{"stringValue": "private"}]}}, {}, {"doubleValue": "NaN"},
                  {"doubleValue": 1}]
        attrs = [{"key": str(i), "value": value} for i, value in enumerate(values)]
        parsed, = self.parse(batch(span(attributes=attrs)))
        self.assertEqual(parsed.attrs, {"0": 23, "1": True, "2": 2.5, "3": None, "4": None, "5": None,
                                        "6": 1.0})
        self.assertIs(type(parsed.attrs["6"]), float)

    def test_unusable_ids_intervals_and_enums_fail(self):
        for fields in ({"traceId": "0" * 32}, {"spanId": "xyz"}, {"parentSpanId": None},
                       {"startTimeUnixNano": 100}, {"endTimeUnixNano": 2**64},
                       {"kind": False}, {"status": {"code": 3}}, {"endTimeUnixNano": "1.0"}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                self.parse(batch(span(**fields)))

    def test_duplicate_id_and_cycles_fail(self):
        with self.assertRaisesRegex(ValueError, "duplicate span ID"):
            self.parse(batch(span()), batch(span()))
        with self.assertRaisesRegex(ValueError, "cycle"):
            self.parse(batch(span(parentSpanId="03" * 8), span(spanId="03" * 8, parentSpanId="02" * 8)))

    def test_duplicate_and_ambiguous_attributes_fail(self):
        attr = {"key": "x", "value": {"stringValue": "a"}}
        with self.assertRaisesRegex(ValueError, "repeated attribute"):
            self.parse(batch(span(attributes=[attr, attr])))
        attr["value"]["boolValue"] = True
        with self.assertRaisesRegex(ValueError, "ambiguous AnyValue"):
            self.parse(batch(span(attributes=[attr])))

    def test_report_position_without_disclosing_raw_payload(self):
        secret = "do-not-print-this"
        self.path.write_text(json.dumps(batch(span())) + '\n{"' + secret + '":', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "line 2") as ctx:
            otlp.load_spans(self.path)
        self.assertNotIn(secret, str(ctx.exception))

    def test_reject_invalid_or_unsupported_envelopes(self):
        for bad in (b'[]', b'{}', b'{"resourceSpans":[]}', b'{"resourceSpans":[],"resourceSpans":[]}',
                    b'{}{}', b'{}\xff', b'{"resourceSpans":NaN}'):
            self.path.write_bytes(bad)
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                otlp.load_spans(self.path)

    def test_bounded_input_limits(self):
        with patch.object(otlp, "MAX_BYTES", 5), self.assertRaisesRegex(ValueError, "MiB limit"):
            self.parse(batch(span()))
        with patch.object(otlp, "MAX_SPANS", 1), self.assertRaisesRegex(ValueError, "exceeds 1 spans"):
            self.parse(batch(span(), span(spanId="03" * 8)))


if __name__ == "__main__":
    unittest.main()
