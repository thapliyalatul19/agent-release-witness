# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Build source-linked observations from one trace, without inferring causation."""

from collections import Counter, defaultdict


_MAPPING_KEYS = {
    "operation_id_attribute", "attempt_attribute", "receipt_event",
    "receipt_id_attribute", "receipt_service",
}


def validate_mapping(raw):
    """Validate a local binding between application telemetry and the receipt contract."""
    if not isinstance(raw, dict) or set(raw) != _MAPPING_KEYS:
        raise ValueError("Mapping must contain exactly: " + ", ".join(sorted(_MAPPING_KEYS)))
    if any(not isinstance(v, str) or not v.strip() for v in raw.values()):
        raise ValueError("Each mapping value must be a nonempty string")
    if raw["operation_id_attribute"] == raw["attempt_attribute"]:
        raise ValueError("Attempt number and logical operation identity need distinct attributes")
    return dict(raw)


def _identity(value):
    """Avoid conflating a numeric ID with a string ID, a flag, or a missing value."""
    if type(value) is int or (isinstance(value, str) and value.strip()):
        return (type(value), value)
    return None


def _category(span):
    attrs = span.attrs

    def has_label(key):
        return isinstance(attrs.get(key), str) and bool(attrs[key].strip())

    if (attrs.get("gen_ai.operation.name") == "execute_tool"
            or has_label("gen_ai.tool.name") or attrs.get("openinference.span.kind") == "TOOL"):
        return "tool"
    if (attrs.get("openinference.span.kind") == "LLM" or has_label("gen_ai.request.model")
            or has_label("gen_ai.response.model")):
        return "model"
    if any(key in attrs for key in ("http.request.method", "http.method",
                                    "http.response.status_code", "http.status_code")):
        return "http"
    return "other"


def _is_timeout(value):
    if not isinstance(value, str):
        return False
    name = value.rsplit(".", 1)[-1].casefold()
    return name in {"timeout", "timeouterror", "timeoutexception", "readtimeout", "connecttimeout",
                    "sockettimeoutexception", "deadline_exceeded"}


def _finding(code, title, detail, span_ids, **extra):
    return {"code": code, "title": title, "detail": detail,
            "span_ids": list(dict.fromkeys(span_ids)), **extra}


def _span_findings(span, by_id, grouped_errors=False):
    refs = [span.span_id]
    if span.parent_id and span.parent_id not in by_id:
        yield _finding("parent_missing", "Parent span absent",
                       "The referenced parent is outside this export.", refs)
    if span.status == "ERROR" and not grouped_errors:
        yield _finding("span_error", "Span reported an error",
                       "The producer set the OpenTelemetry span status to ERROR.", refs)
    exceptions = [idx for idx, event in enumerate(span.events) if event.name == "exception"]
    if exceptions:
        yield _finding("exception_recorded", "Exception recorded",
                       f"{len(exceptions)} exception event(s) on this span.", refs,
                       event_indices=exceptions)
    timeout_events = [idx for idx in exceptions
                      if _is_timeout(span.events[idx].attrs.get("exception.type"))]
    if _is_timeout(span.attrs.get("error.type")) or timeout_events:
        yield _finding("timeout_recorded", "Timeout recorded",
                       "The instrumented component reported a timeout. The downstream outcome "
                       "requires separate evidence.", refs, event_indices=timeout_events)
    status = span.attrs.get("http.response.status_code", span.attrs.get("http.status_code"))
    # Some exporters, including Aspire's dashboard, stringify semantic-convention attributes.
    if isinstance(status, str) and len(status) == 3 and status.isascii() and status.isdigit():
        status = int(status)
    if type(status) is int and 400 <= status <= 599:
        yield _finding("http_error", f"HTTP {status} response",
                       "The instrumented component recorded this HTTP response code.", refs)
    resends = span.attrs.get("http.request.resend_count", span.attrs.get("http.resend_count"))
    if type(resends) is int and resends > 0:
        yield _finding("http_resend", "HTTP resend recorded",
                       f"The HTTP resend count is {resends}. This can include redirects, "
                       "authentication challenges or retries.", refs)


def _nearest_attempts(by_id, attempts):
    """Resolve ancestry once, including partial or cyclic exports."""
    owner = dict(attempts)
    for span_id in by_id:
        path = {}
        current = span_id
        while current in by_id and current not in owner and current not in path:
            path[current] = None
            current = by_id[current].parent_id
        ancestor = owner.get(current)
        for item in path:
            owner[item] = ancestor
    return owner


def _mapped_operations(spans, by_id, mapping, findings):
    groups = defaultdict(list)
    attempts = {}
    for span in spans:
        if span.kind != "CLIENT":
            continue
        key = _identity(span.attrs.get(mapping["operation_id_attribute"]))
        ordinal = span.attrs.get(mapping["attempt_attribute"])
        if key is not None and type(ordinal) is int and ordinal > 0:
            groups[key].append((span.span_id, ordinal))
            attempts[span.span_id] = span.span_id
        elif mapping["operation_id_attribute"] in span.attrs or mapping["attempt_attribute"] in span.attrs:
            # A partially marked inner operation must never contribute its receipts to an outer one.
            attempts[span.span_id] = None
            findings.append(_finding(
                "attempt_unmapped", "Attempt metadata incomplete",
                "This marked client span needs an operation ID and a positive integer attempt number.",
                [span.span_id]))

    owners = _nearest_attempts(by_id, attempts)
    receipts = defaultdict(list)
    for span in spans:
        if span.kind != "SERVER" or span.service != mapping["receipt_service"]:
            continue
        for idx, event in enumerate(span.events):
            if event.name != mapping["receipt_event"]:
                continue
            record = _identity(event.attrs.get(mapping["receipt_id_attribute"]))
            owner = owners.get(span.span_id)
            if owner is None or record is None:
                findings.append(_finding(
                    "receipt_unlinked", "Receipt excluded",
                    "This event lacks a usable record ID or a parent chain to a mapped attempt.",
                    [span.span_id], event_indices=[idx]))
                continue
            key_name = mapping["operation_id_attribute"]
            expected_key = _identity(by_id[owner].attrs[key_name])
            if any(key_name in attrs and _identity(attrs[key_name]) != expected_key
                   for attrs in (span.attrs, event.attrs)):
                findings.append(_finding(
                    "receipt_identity_mismatch", "Receipt identity conflicts with the attempt",
                    "The writer span or receipt contains a different or unusable operation ID. "
                    "This record is excluded from the operation.", [span.span_id, owner], event_indices=[idx]))
                continue
            receipts[owner].append((record, span.span_id, idx))

    operations = []
    for number, group in enumerate(groups.values(), 1):
        op = f"operation-{number}"
        span_ids = [ref for ref, ordinal in group]
        ordinals = Counter(ordinal for ref, ordinal in group)
        retry_ids = [ref for ref, ordinal in group if ordinal > 1]
        if retry_ids:
            findings.append(_finding("retry_recorded", "Numbered retry recorded",
                            f"For {op}, the client recorded an attempt number greater than one.",
                            retry_ids))
        ambiguous_ids = [ref for ref, ordinal in group if ordinals[ordinal] > 1]
        if ambiguous_ids:
            findings.append(_finding(
                "repeated_attempt_number", "Ambiguous attempt numbering",
                f"Multiple client spans share an attempt number for {op}. Check operation-key "
                "uniqueness and instrumentation before attributing records.", ambiguous_ids))
        records = {}
        evidence = []
        for ref in span_ids:
            for record, server_id, idx in receipts[ref]:
                alias = records.setdefault(record, f"record-{len(records) + 1}")
                evidence.append({"record": alias, "span_id": server_id, "event_index": idx,
                                 "attempt_span_id": ref})
        source_ids = list(dict.fromkeys(span_ids + [r["span_id"] for r in evidence]))
        if ambiguous_ids:
            outcome = "unconfirmed"
        elif len(records) > 1:
            outcome = "multiple_records_observed"
            findings.append(_finding(outcome, "Multiple committed record IDs observed",
                            f"Receipts report {len(records)} distinct records for {op}. "
                            "The mapping declares that this operation intends one record.", source_ids))
        elif records:
            outcome = "one_record_observed"
        else:
            outcome = "unconfirmed"
        if outcome == "unconfirmed":
            detail = ("Attempt numbering is ambiguous." if ambiguous_ids
                      else "No qualifying committed-record receipt is linked to the observed attempts.")
            findings.append(_finding("operation_unconfirmed", "Operation outcome unconfirmed",
                            f"For {op}: {detail}", source_ids))
        operations.append({"id": op, "attempts": len(group), "observed_attempt_numbers": sorted(ordinals),
                           "attempt_spans": [{"number": ordinal, "span_id": ref} for ref, ordinal in group],
                           "receipt_count": len(records), "outcome": outcome, "span_ids": source_ids,
                           "receipts": evidence})
    return operations


def analyze(spans, mapping=None, show_labels=False, review=None):
    """Analyze one trace. Input span, service, event and attribute strings are withheld by default."""
    spans = sorted(spans, key=lambda s: (s.start_ns, s.end_ns, s.span_id))
    if not spans or len({s.trace_id for s in spans}) != 1:
        raise ValueError("Select exactly one nonempty trace for analysis")
    by_id = {s.span_id: s for s in spans}
    if len(by_id) != len(spans):
        raise ValueError("Conflicting or duplicate span IDs in the selected trace")
    base = spans[0].start_ns
    findings = []
    timeline = []
    service_aliases = {}
    span_aliases = {}
    for span in spans:
        service = service_aliases.setdefault(span.service, f"service-{len(service_aliases) + 1}")
        operation = span_aliases.setdefault(span.name, f"span-name-{len(span_aliases) + 1}")
        timeline.append({
            "span_id": span.span_id, "parent_id": span.parent_id, "source": span.source,
            "start_offset_ns": span.start_ns - base, "duration_ns": span.end_ns - span.start_ns,
            "kind": span.kind, "status": span.status, "category": _category(span),
            "operation": span.name if show_labels else operation,
            "service": span.service if show_labels else service,
        })
        findings.extend(_span_findings(span, by_id, grouped_errors=review is not None))
    operations = [] if mapping is None else _mapped_operations(
        spans, by_id, validate_mapping(mapping), findings)
    mapping_state = "not_supplied" if mapping is None else ("matched" if operations else "no_matching_attempts")
    if review is not None:
        findings = list(review["findings"]) + findings
    report = {"schema_version": "1.0", "trace_id": spans[0].trace_id, "span_count": len(spans),
            "duration_ns": max(s.end_ns for s in spans) - base, "labels_included": bool(show_labels),
            "mapping_state": mapping_state, "timeline": timeline, "findings": findings,
            "operations": operations}
    if review is not None:
        report["transcript"] = {"summary": review["summary"], "groups": review["groups"],
                                "summary_line": review["summary_line"]}
    return report
