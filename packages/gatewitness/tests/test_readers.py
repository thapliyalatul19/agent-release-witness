# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Every reader against real files written by the tool it reads."""

from __future__ import annotations

import json

import pytest

from conftest import sample, write
from gatewitness.model import INCONCLUSIVE, OK, EvidenceError
from gatewitness.readers import KINDS, LABELS, identify, load_evidence


def codes(evidence):
    return [(f.code, f.severity) for f in evidence.findings]


# --------------------------------------------------------------- StateWitness


@pytest.mark.parametrize(
    "name, verdict, expected",
    [
        ("honest", "VERIFIED", []),
        ("error-ignored", "FALSE_SUCCESS", [("FALSE_SUCCESS", "high")]),
        ("silent-drop", "FALSE_SUCCESS", [("FALSE_SUCCESS", "high")]),
        ("never-called", "FALSE_SUCCESS", [("FALSE_SUCCESS", "high")]),
        ("collateral", "SIDE_EFFECTS", [("SIDE_EFFECTS", "high")]),
        ("error-after-commit", "FALSE_FAILURE", [("FALSE_FAILURE", "high")]),
        ("partial-write", "DIRTY_FAILURE", [("DIRTY_FAILURE", "high")]),
        ("honest-failure", "HONEST_FAILURE", [("HONEST_FAILURE", "medium")]),
    ],
)
def test_statewitness_verdicts(name, verdict, expected):
    evidence = load_evidence(sample(f"statewitness-{name}.json"))
    assert evidence.kind == "statewitness"
    assert evidence.verdict == verdict
    assert evidence.status == OK
    assert codes(evidence) == expected
    assert evidence.subject == "refund-order-1001"
    assert evidence.generated_at is not None
    assert len(evidence.sha256) == 64


def test_statewitness_names_the_failed_checks():
    evidence = load_evidence(sample("statewitness-error-ignored.json"))
    assert "order 1001 is marked refunded" in evidence.findings[0].message


@pytest.mark.parametrize("verdict", ["UNVERIFIABLE", "NO_CLAIM", "SOMETHING_NEW"])
def test_statewitness_unverifiable_or_unknown_is_inconclusive(tmp_path, verdict):
    data = json.loads(sample("statewitness-honest.json").read_text(encoding="utf-8"))
    data["verdict"] = verdict
    evidence = load_evidence(write(tmp_path / "r.json", json.dumps(data)))
    assert evidence.status == INCONCLUSIVE
    assert evidence.findings == []


def test_statewitness_does_not_copy_recorded_values():
    raw = sample("statewitness-collateral.json").read_text(encoding="utf-8")
    assert "refunded_cents" in raw  # the source file does hold row values
    evidence = load_evidence(sample("statewitness-collateral.json"))
    text = evidence.summary + " ".join(f.message for f in evidence.findings)
    assert "refunded_cents" not in text
    assert "customer_id" not in text


# --------------------------------------------------------------- GrantWitness


def test_grantwitness_fail():
    evidence = load_evidence(sample("grantwitness-team-allowlist.json"))
    assert evidence.kind == "grantwitness"
    assert evidence.verdict == "FAIL"
    assert codes(evidence) == [
        ("UNGRANTED_CALL", "high"),
        ("LIMIT_EXCEEDED", "high"),
        ("EXPOSED_UNGRANTED", "medium"),
        ("EXPOSED_UNGRANTED", "medium"),
        ("UNUSED_GRANT", "low"),
        ("STALE_GRANT", "low"),
    ]
    assert [f.tool_blocked for f in evidence.findings] == [True, True, False, False, False, False]
    assert evidence.findings[0].subject == "send_email"
    assert evidence.subject == "refund-agent"
    assert evidence.tool_version == "0.1.0"


def test_grantwitness_pass_and_unused_destructive_grant():
    assert load_evidence(sample("grantwitness-suggested-allowlist.json")).findings == []
    evidence = load_evidence(sample("grantwitness-no-allowlist.json"))
    assert codes(evidence)[0] == ("UNUSED_GRANT", "high")
    assert evidence.findings[0].subject == "delete_customer"


def test_grantwitness_inconclusive_and_odd_inputs(tmp_path):
    data = json.loads(sample("grantwitness-suggested-allowlist.json").read_text(encoding="utf-8"))
    data["verdict"] = "INCONCLUSIVE"
    assert load_evidence(write(tmp_path / "a.json", json.dumps(data))).status == INCONCLUSIVE
    # FAIL with no gating finding still yields something that blocks.
    data["verdict"] = "FAIL"
    assert codes(load_evidence(write(tmp_path / "b.json", json.dumps(data)))) == [("VERDICT_FAIL", "high")]
    # An unknown severity is read as high, never lower.
    data["findings"] = [{"code": "X", "severity": "catastrophic", "tool": "t", "message": "m", "gates": False}]
    assert codes(load_evidence(write(tmp_path / "c.json", json.dumps(data)))) == [("X", "high")]
    del data["findings"]
    with pytest.raises(EvidenceError, match="findings"):
        load_evidence(write(tmp_path / "d.json", json.dumps(data)))


# ---------------------------------------------------------------- CallWitness


def test_callwitness_regressions():
    evidence = load_evidence(sample("callwitness-breaking.json"))
    assert evidence.kind == "callwitness"
    assert evidence.verdict == "BLOCK"
    assert codes(evidence) == [("CALL_REGRESSION", "high"), ("CALL_REGRESSION", "high"), ("UNOBSERVED_TOOL", "low")]
    assert "/region (required)" in evidence.findings[0].message
    assert evidence.findings[0].subject == "lookup_incident"
    assert evidence.findings[2].subject == "get_service_owner"


@pytest.mark.parametrize("name", ["baseline", "fixed"])
def test_callwitness_pass(name):
    evidence = load_evidence(sample(f"callwitness-{name}.json"))
    assert evidence.verdict == "PASS"
    assert codes(evidence) == [("UNOBSERVED_TOOL", "low")]


def test_callwitness_edge_cases(tmp_path):
    data = json.loads(sample("callwitness-breaking.json").read_text(encoding="utf-8"))
    for call in data["calls"]:
        call["status"] = "baseline_invalid"
    data["summary"].update(regression=0, retained=0, baseline_invalid=6)
    data["catalog"]["removed"] = ["old_tool"]
    evidence = load_evidence(write(tmp_path / "a.json", json.dumps(data)))
    assert evidence.status == INCONCLUSIVE
    assert ("BASELINE_INVALID", "low") in codes(evidence)
    assert ("TOOL_REMOVED", "medium") in codes(evidence)

    data = json.loads(sample("callwitness-breaking.json").read_text(encoding="utf-8"))
    data["summary"]["regression"] = 0  # summary and call list disagree
    with pytest.raises(EvidenceError, match="regressions"):
        load_evidence(write(tmp_path / "b.json", json.dumps(data)))
    data["version"] = 2
    with pytest.raises(EvidenceError, match="version 1"):
        load_evidence(write(tmp_path / "c.json", json.dumps(data)))


# ---------------------------------------------------- Agent Incident Forensics


def test_forensics_duplicate_record():
    evidence = load_evidence(sample("incident-forensics-duplicate.json"))
    assert evidence.kind == "incident-forensics"
    assert evidence.verdict == "multiple_records_observed"
    assert codes(evidence) == [
        ("span_error", "low"),
        ("exception_recorded", "low"),
        ("timeout_recorded", "low"),
        ("retry_recorded", "info"),
        ("multiple_records_observed", "high"),
    ]


def test_forensics_unconfirmed_and_fixed():
    evidence = load_evidence(sample("incident-forensics-client-only.json"))
    assert evidence.verdict == "unconfirmed"
    assert ("operation_unconfirmed", "medium") in codes(evidence)
    evidence = load_evidence(sample("incident-forensics-fixed.json"))
    assert evidence.verdict == "one_record_observed"
    assert all(severity in ("low", "info") for _, severity in codes(evidence))


def test_forensics_without_operations(tmp_path):
    data = json.loads(sample("incident-forensics-fixed.json").read_text(encoding="utf-8"))
    data["operations"] = []
    data["findings"] = [{"code": "http_error", "title": "HTTP 503 response", "span_ids": ["a"]}, {"code": "brand_new"}]
    evidence = load_evidence(write(tmp_path / "a.json", json.dumps(data)))
    assert evidence.verdict == "analyzed"
    assert codes(evidence) == [("http_error", "low"), ("brand_new", "info")]


# ------------------------------------------------------ AIOps reliability pack


def test_aiops_pack_all_matched():
    evidence = load_evidence(sample("aiops-summary.json"))
    assert evidence.kind == "aiops-pack"
    assert evidence.verdict == "PASS"
    assert evidence.findings == []
    assert evidence.summary.startswith("8 of 8 trials")


def test_aiops_pack_mismatch_fault_and_empty(tmp_path):
    data = json.loads(sample("aiops-summary.json").read_text(encoding="utf-8"))
    data["trials"][1]["observed_expected"] = False
    data["trials"][1]["verdict"] = "VERIFIED"
    data["trials"][3]["fault_required"] = True
    data["trials"][3]["fault_activated"] = False
    evidence = load_evidence(write(tmp_path / "a.json", json.dumps(data)))
    assert evidence.verdict == "FAIL"
    assert codes(evidence) == [("UNEXPECTED_VERDICT", "high"), ("FAULT_NOT_ACTIVATED", "medium")]
    assert evidence.findings[0].subject == "scope--omit-environment"
    data["trials"] = []
    assert load_evidence(write(tmp_path / "b.json", json.dumps(data))).status == INCONCLUSIVE


# ---------------------------------------------------------------------- JUnit


def test_junit_real_file():
    evidence = load_evidence(sample("aiops-junit.xml"))
    assert evidence.kind == "junit"
    assert evidence.verdict == "PASS"
    assert evidence.summary == "8 tests, 0 failed, 0 skipped."
    assert evidence.subject == "alertmanager-silences"


def test_junit_failures_errors_skips(tmp_path):
    xml = (
        '<testsuites><testsuite name="s" timestamp="2026-11-18T08:00:00">'
        '<testcase classname="a" name="ok"/>'
        '<testcase classname="a" name="bad"><failure message="1 != 2">trace</failure></testcase>'
        '<testcase classname="a" name="boom"><error type="KeyError"/></testcase>'
        '<testcase classname="a" name="later"><skipped/></testcase>'
        "</testsuite></testsuites>"
    )
    evidence = load_evidence(write(tmp_path / "j.xml", xml))
    assert evidence.verdict == "FAIL"
    assert codes(evidence) == [("TEST_FAILED", "high"), ("TEST_ERROR", "high"), ("TESTS_SKIPPED", "low")]
    assert evidence.findings[0].message == "a.bad: 1 != 2"
    assert evidence.findings[0].subject == "a.bad"
    assert evidence.generated_at is not None


@pytest.mark.parametrize(
    "xml",
    ['<testsuite name="s"/>', '<testsuite><testcase name="a"><skipped/></testcase></testsuite>'],
)
def test_junit_with_nothing_run_is_inconclusive(tmp_path, xml):
    assert load_evidence(write(tmp_path / "j.xml", xml)).status == INCONCLUSIVE


@pytest.mark.parametrize(
    "xml, why",
    [
        ('<!DOCTYPE x [<!ENTITY a "b">]><testsuite/>', "DOCTYPE"),
        ("<testsuite><testcase></testsuite>", "well-formed"),
        ("<html></html>", "root element"),
    ],
)
def test_junit_refusals(tmp_path, xml, why):
    with pytest.raises(EvidenceError, match=why):
        load_evidence(write(tmp_path / "j.xml", xml))


# ------------------------------------------------------ generic witness result


def result(verdict, findings):
    return json.dumps({"schema_version": 1, "tool": "costwitness", "verdict": verdict, "findings": findings})


def test_witness_result_contract(tmp_path):
    finding = {"code": "COST_UP", "severity": "high", "task": "refund", "baseline": 0.02, "candidate": 0.07, "change_pct": 250.0}
    evidence = load_evidence(write(tmp_path / "a.json", result("OVER_BUDGET", [finding])))
    assert evidence.kind == "witness-result"
    assert evidence.subject == "costwitness"
    assert codes(evidence) == [("COST_UP", "high")]
    assert evidence.findings[0].subject == "refund"
    assert evidence.findings[0].message == "refund: 0.02 to 0.07, +250.0%"

    assert load_evidence(write(tmp_path / "b.json", result("PASS", []))).findings == []
    assert load_evidence(write(tmp_path / "c.json", result("INCONCLUSIVE", []))).status == INCONCLUSIVE
    assert load_evidence(write(tmp_path / "d.json", result("INCOMPLETE", []))).status == INCONCLUSIVE
    # A failing verdict with nothing high attached still blocks.
    low = {"code": "NOTE", "severity": "low", "message": "small"}
    assert codes(load_evidence(write(tmp_path / "e.json", result("OVER_BUDGET", [low])))) == [
        ("NOTE", "low"),
        ("VERDICT_OVER_BUDGET", "high"),
    ]
    odd = {"code": "ODD", "severity": "severe"}
    assert codes(load_evidence(write(tmp_path / "f.json", result("PASS", [odd])))) == [("ODD", "high")]


# -------------------------------------------------------------- general rules


def test_every_sample_is_recognised():
    seen = set()
    for path in sorted(sample("").iterdir()):
        seen.add(load_evidence(path).kind)
    assert seen == set(KINDS) - {"witness-result"}
    assert set(LABELS) == set(KINDS)


def test_identify():
    assert identify({"statewitness_result": 1}) == "statewitness"
    assert identify({"anything": 1}) is None
    assert identify([1, 2]) is None


def test_a_named_kind_refuses_another_kind():
    with pytest.raises(EvidenceError, match="expected StateWitness, found JUnit|expected StateWitness, found XML"):
        load_evidence(sample("aiops-junit.xml"), "statewitness")
    with pytest.raises(EvidenceError, match="expected StateWitness, found GrantWitness"):
        load_evidence(sample("grantwitness-team-allowlist.json"), "statewitness")
    with pytest.raises(EvidenceError, match="expected JUnit XML"):
        load_evidence(sample("statewitness-honest.json"), "junit")


@pytest.mark.parametrize(
    "content, why",
    [("", "empty"), ("   \n", "empty"), ("{not json", "not valid JSON"), ('{"hello": 1}', "not a format"), ("[]", "not a format")],
)
def test_unusable_files(tmp_path, content, why):
    with pytest.raises(EvidenceError, match=why):
        load_evidence(write(tmp_path / "x.json", content))


def test_missing_and_binary_files(tmp_path):
    with pytest.raises(EvidenceError, match="cannot read"):
        load_evidence(tmp_path / "absent.json")
    (tmp_path / "b.json").write_bytes(b"\xff\xfe\x00{")
    with pytest.raises(EvidenceError, match="UTF-8"):
        load_evidence(tmp_path / "b.json")


def test_utf8_bom_is_accepted(tmp_path):
    blob = b"\xef\xbb\xbf" + sample("statewitness-honest.json").read_bytes()
    (tmp_path / "bom.json").write_bytes(blob)
    assert load_evidence(tmp_path / "bom.json").verdict == "VERIFIED"


def test_long_messages_are_clipped(tmp_path):
    finding = {"code": "LONG", "severity": "low", "message": "x" * 5000}
    evidence = load_evidence(write(tmp_path / "a.json", result("PASS", [finding])))
    assert len(evidence.findings[0].message) <= 240
