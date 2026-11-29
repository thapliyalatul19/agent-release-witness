# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
import json
import unittest
from types import SimpleNamespace

from incident_forensics.analysis import analyze, validate_mapping


MAPPING = {
    "operation_id_attribute": "order.intent",
    "attempt_attribute": "order.attempt",
    "receipt_service": "fulfillment",
    "receipt_event": "order.committed",
    "receipt_id_attribute": "order.id",
}


def span(ref, *, parent=None, kind="INTERNAL", attrs=None, events=(), service="caller",
         name="sensitive-operation", start=10, end=12, status="UNSET", trace="a" * 32):
    return SimpleNamespace(trace_id=trace, span_id=f"{ref:016x}", parent_id=(
        f"{parent:016x}" if parent is not None else None), name=name, service=service, kind=kind,
        start_ns=start, end_ns=end, status=status, attrs=attrs or {}, events=events,
        source=f"batch 1, span {ref}")


def client(ref, key, ordinal, **kwargs):
    return span(ref, kind="CLIENT", attrs={"order.intent": key, "order.attempt": ordinal}, **kwargs)


def receipt(ref, parent, key, service="fulfillment", event="order.committed", kind="SERVER"):
    return span(ref, parent=parent, kind=kind, service=service,
                events=[SimpleNamespace(name=event, attrs={"order.id": key}, time_ns=10)])


class AnalysisTests(unittest.TestCase):
    def test_application_mapping_is_optional_and_fails_closed(self):
        record = analyze([client(1, "create-12", 3)])
        self.assertEqual([], record["operations"])
        self.assertEqual([], record["findings"])
        self.assertEqual("not_supplied", record["mapping_state"])
        for invalid in (None, [], {}, {**MAPPING, "command": "anything"},
                        {**MAPPING, "receipt_event": 3}, {**MAPPING, "receipt_event": ""},
                        {**MAPPING, "attempt_attribute": MAPPING["operation_id_attribute"]}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                validate_mapping(invalid)

    def test_distinct_receipts_require_linked_server_side_events(self):
        steps = [client(1, "intent-AC", 1), client(2, "intent-AC", 2),
                 receipt(3, 1, "private-record-1"), receipt(4, 2, "private-record-2")]
        result = analyze(steps, MAPPING)
        op = result["operations"][0]
        self.assertEqual("matched", result["mapping_state"])
        self.assertEqual(([1, 2], 2, "multiple_records_observed"),
                         (op["observed_attempt_numbers"], op["receipt_count"], op["outcome"]))
        self.assertEqual([steps[2].span_id, steps[3].span_id], [r["span_id"] for r in op["receipts"]])
        self.assertEqual(0, op["receipts"][1]["event_index"])
        safe = json.dumps(result)
        for secret in ("intent-AC", "private-record", "sensitive-operation", "fulfillment"):
            self.assertNotIn(secret, safe)

    def test_multiple_attempts_can_share_a_record(self):
        group = [client(1, 3, 1), client(2, 3, 2), span(5, parent=1),
                 receipt(3, 5, "same"), receipt(4, 2, "same")]
        op = analyze(group, MAPPING)["operations"][0]
        self.assertEqual("one_record_observed", op["outcome"])
        self.assertEqual(1, op["receipt_count"])
        self.assertEqual(["record-1", "record-1"], [r["record"] for r in op["receipts"]])

    def test_repeated_call_names_without_correlation_do_not_become_retries(self):
        steps = [span(1), span(2), client(3, "intent", True),
                 client(4, "intent", "2"), client(5, "", 2)]
        result = analyze(steps, MAPPING)
        self.assertEqual([], result["operations"])
        self.assertEqual("no_matching_attempts", result["mapping_state"])
        self.assertEqual(["attempt_unmapped"] * 3, [f["code"] for f in result["findings"]])

    def test_partially_marked_nested_client_fences_its_receipts(self):
        steps = [client(1, "outer", 1), receipt(2, 1, "outer-record"),
                 span(3, kind="CLIENT", parent=1, attrs={"order.intent": "inner"}),
                 receipt(4, 3, "inner-record")]
        result = analyze(steps, MAPPING)
        self.assertEqual(1, result["operations"][0]["receipt_count"])
        self.assertEqual("one_record_observed", result["operations"][0]["outcome"])
        self.assertEqual({"receipt_unlinked", "attempt_unmapped"},
                         {f["code"] for f in result["findings"]})

    def test_report_unknown_for_untrusted_missing_and_unlinked_receipts(self):
        steps = [client(1, "intent", 2), receipt(2, 1, "id", service="other"),
                 receipt(3, 1, "id", event="before_commit"), receipt(4, 1, "id", kind="CLIENT"),
                 receipt(5, 99, "id"), receipt(6, 1, False)]
        result = analyze(steps, MAPPING)
        self.assertEqual("unconfirmed", result["operations"][0]["outcome"])
        self.assertEqual(0, result["operations"][0]["receipt_count"])
        self.assertEqual([2], result["operations"][0]["observed_attempt_numbers"])
        codes = [f["code"] for f in result["findings"]]
        self.assertEqual(2, codes.count("receipt_unlinked"))
        self.assertIn("parent_missing", codes)
        self.assertIn("retry_recorded", codes)

    def test_distinct_intents_and_ambiguous_ordinals_do_not_confirm_duplicates(self):
        steps = [client(1, "11", 1), client(2, 11, 1), client(3, "11", 1),
                 receipt(4, 1, 100), receipt(5, 2, 200), receipt(6, 3, 300)]
        ops = analyze(steps, MAPPING)["operations"]
        self.assertEqual(["unconfirmed", "one_record_observed"], [x["outcome"] for x in ops])

    def test_writer_and_event_operation_ids_must_agree_with_the_linked_attempt(self):
        for level in ("span", "event"):
            for contradictory in ("other", 12, None):
                with self.subTest(level=level, contradiction=contradictory):
                    good, wrong = receipt(3, 1, "A"), receipt(4, 1, "B")
                    good.attrs["order.intent"] = "12"
                    good.events[0].attrs["order.intent"] = "12"
                    evidence = wrong if level == "span" else wrong.events[0]
                    evidence.attrs["order.intent"] = contradictory
                    report = analyze([client(1, "12", 1), client(2, "other", 1), good, wrong], MAPPING)
                    self.assertEqual(["one_record_observed", "unconfirmed"],
                                     [o["outcome"] for o in report["operations"]])
                    self.assertEqual([1, 0], [o["receipt_count"] for o in report["operations"]])
                    finding = next(f for f in report["findings"] if f["code"] == "receipt_identity_mismatch")
                    self.assertEqual([wrong.span_id, client(1, "12", 1).span_id], finding["span_ids"])
                    self.assertEqual([0], finding["event_indices"])

    def test_only_contradictory_receipt_leaves_outcome_unconfirmed(self):
        wrong = receipt(2, 1, "A")
        wrong.events[0].attrs["order.intent"] = "second-operation"
        report = analyze([client(1, "first-operation", 3), wrong], MAPPING)
        self.assertEqual("unconfirmed", report["operations"][0]["outcome"])
        self.assertEqual(0, report["operations"][0]["receipt_count"])

    def test_generic_source_evidence_preserves_status_exception_and_http_resend_semantics(self):
        event = SimpleNamespace(name="exception", attrs={
            "exception.type": "network.TimeoutError", "exception.message": "customer@example.com"},
            time_ns=50)
        steps = [span(4, start=40, end=60, parent=3, kind="CLIENT", events=[event],
                      attrs={"http.response.status_code": 503, "http.request.resend_count": 2},
                      status="ERROR"),
                 span(5, start=20, end=22, attrs={"gen_ai.tool.name": "private-name"})]
        result = analyze(steps)
        self.assertEqual(40, result["duration_ns"])
        self.assertEqual(["tool", "http"], [s["category"] for s in result["timeline"]])
        evidence = {f["code"]: f for f in result["findings"]}
        self.assertEqual({"span_error", "http_error", "http_resend", "exception_recorded",
                          "timeout_recorded", "parent_missing"}, set(evidence))
        self.assertEqual([steps[0].span_id], evidence["timeout_recorded"]["span_ids"])
        self.assertEqual([0], evidence["timeout_recorded"]["event_indices"])
        self.assertNotIn("customer@", json.dumps(result))
        labelled = json.dumps(analyze(steps, show_labels=True))
        self.assertIn("sensitive-operation", labelled)
        self.assertNotIn("customer@", labelled)
        self.assertNotIn("private-name", labelled)

    def test_mixed_or_ambiguous_spans_are_rejected(self):
        for spans in ([], [span(1), span(1)], [span(1), span(2, trace="b" * 32)]):
            with self.subTest(spans=spans), self.assertRaises(ValueError):
                analyze(spans)

    def test_stringified_http_status_requires_exactly_three_ascii_digits(self):
        for value, expected in (("502", True), ("200", False), ("50", False),
                                (" 502", False), ("５０２", False)):
            with self.subTest(value=value):
                report = analyze([span(1, attrs={"http.response.status_code": value})])
                self.assertEqual(expected, any(f["code"] == "http_error" for f in report["findings"]))

    def test_broken_or_cyclic_parent_chains_do_not_link_receipts(self):
        report = analyze([client(1, "key", 2), span(2, parent=3), receipt(3, 2, "orphan")], MAPPING)
        self.assertEqual("unconfirmed", report["operations"][0]["outcome"])


if __name__ == "__main__":
    unittest.main()
