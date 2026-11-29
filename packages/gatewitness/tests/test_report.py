# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Every report format, from one blocked, one waived and one incomplete decision."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET

import pytest

from conftest import NOW, write
from gatewitness.gate import evaluate
from gatewitness.policy import load_policy
from gatewitness.readers import load_evidence
from gatewitness.report import to_dict, to_html, to_json, to_junit, to_markdown, to_text

POLICY = """
release: shop <1.4> & more
checks:
  - id: outcome
    kind: statewitness
    files: evidence/sw.json
  - id: permissions
    kind: grantwitness
    files: evidence/gw.json
  - id: tests
    kind: junit
    files: evidence/tests.xml
  - id: cost
    files: evidence/cost.json
    required: false
waivers:
  - check: permissions
    code: UNUSED_GRANT
    subject: delete_customer
    reason: Removed in <1.4.1> | tracked
    owner: payments-lead
    expires: 2026-11-20
  - check: outcome
    code: SIDE_EFFECTS
    reason: never matches
    owner: nobody
    expires: 2026-01-01
"""


@pytest.fixture
def mixed(release):
    """outcome BLOCKED, permissions PASS with a waiver, tests INCOMPLETE, cost SKIPPED."""
    return release(POLICY, {"sw.json": "statewitness-collateral.json", "gw.json": "grantwitness-no-allowlist.json"})


def test_text(mixed):
    text = to_text(mixed)
    assert text.startswith("GateWitness for shop <1.4> & more: BLOCKED\n")
    assert "1 finding blocks the release in 1 of 3 checks. 1 check also lacks usable evidence." in text
    assert "blocks       SIDE_EFFECTS (high) [evidence/sw.json]" in text
    assert "no evidence  MISSING_EVIDENCE: No file matches evidence/tests.xml." in text
    assert "waived       UNUSED_GRANT (high)" in text
    assert "Waived by payments-lead until 2026-11-20" in text
    assert "active until 2026-11-20 (2 days left), used 1 time" in text
    assert "EXPIRED on 2026-01-01" in text
    assert "1 active waiver expires within 7 days." in text
    assert "cost" in text and "SKIPPED" in text
    assert text.endswith("Exit code 1.\n")
    assert "\033[" not in text
    assert "\033[31m" in to_text(mixed, color=True)


def test_json_follows_the_witness_result_contract(mixed, tmp_path):
    data = json.loads(to_json(mixed))
    assert (data["schema_version"], data["tool"], data["verdict"], data["exit_code"]) == (1, "gatewitness", "BLOCKED", 1)
    assert [c["status"] for c in data["checks"]] == ["BLOCKED", "PASS", "INCOMPLETE", "SKIPPED"]
    states = {(f["code"], f["state"]) for f in data["findings"]}
    assert ("SIDE_EFFECTS", "blocks") in states
    assert ("UNUSED_GRANT", "waived") in states
    assert ("MISSING_EVIDENCE", "no-evidence") in states
    waived = next(f for f in data["findings"] if f["state"] == "waived")
    assert waived["waiver"] == {"owner": "payments-lead", "reason": "Removed in <1.4.1> | tracked", "expires": "2026-11-20", "applied": True}
    assert [w["state"] for w in data["waivers"]] == ["active", "expired"]
    assert len(data["checks"][0]["files"][0]["sha256"]) == 64
    assert len(data["policy"]["sha256"]) == 64
    assert data == to_dict(mixed)

    # One gate's decision is readable as evidence by another.
    evidence = load_evidence(write(tmp_path / "decision.json", to_json(mixed)))
    assert evidence.kind == "witness-result"
    assert evidence.subject == "gatewitness"
    assert any(f.code == "SIDE_EFFECTS" and f.severity == "high" for f in evidence.findings)


def test_a_nested_gate(mixed, release, tmp_path):
    write(tmp_path / "evidence" / "inner.json", to_json(mixed))
    outer = release("checks:\n  - id: inner\n    kind: witness-result\n    files: evidence/inner.json\n", {})
    assert outer.verdict == "BLOCKED"


def test_an_incomplete_decision_is_inconclusive_as_evidence(release, tmp_path):
    inner = release("checks:\n  - id: a\n    files: evidence/none.json\n", {})
    assert inner.verdict == "INCOMPLETE"
    evidence = load_evidence(write(tmp_path / "d.json", to_json(inner)))
    assert evidence.status == "inconclusive"


def test_markdown(mixed):
    text = to_markdown(mixed)
    assert text.startswith("## ❌ GateWitness for shop <1.4> & more: BLOCKED\n")
    assert "| outcome | ❌ BLOCKED | 1 | 1 | 0 | StateWitness |" in text
    assert "| cost | ➖ SKIPPED | 0 | 0 | 0 | - |" in text
    assert "| tests | no evidence | MISSING_EVIDENCE |" in text
    assert "**Waivers**" in text
    for line in text.splitlines():
        if line.startswith("|"):
            assert line.count("|") - line.count("\\|") in (6, 7), line


def test_junit(mixed):
    root = ET.fromstring(to_junit(mixed).split("\n", 1)[1])
    assert root.attrib["tests"] == "4"
    assert (root.attrib["failures"], root.attrib["errors"], root.attrib["skipped"]) == ("1", "1", "1")
    cases = {c.attrib["name"]: c for c in root.iter("testcase")}
    assert "SIDE_EFFECTS" in cases["outcome"].find("failure").text
    assert "MISSING_EVIDENCE" in cases["tests"].find("error").text
    assert cases["cost"].find("skipped") is not None
    assert len(cases["permissions"]) == 0
    # and GateWitness can read its own JUnit back
    assert root.attrib["name"] == "gatewitness shop <1.4> & more"


def test_junit_round_trip(mixed, tmp_path):
    evidence = load_evidence(write(tmp_path / "d.xml", to_junit(mixed)))
    assert evidence.verdict == "FAIL"
    assert [f.code for f in evidence.findings] == ["TEST_FAILED", "TEST_ERROR", "TESTS_SKIPPED"]


def test_html_is_self_contained_and_escaped(mixed):
    page = to_html(mixed)
    assert page.startswith("<!doctype html>")
    assert "shop &lt;1.4&gt; &amp; more" in page
    assert "<1.4>" not in page
    assert "Removed in &lt;1.4.1&gt; | tracked" in page
    assert '<div class="verdict BLOCKED"><b>BLOCKED</b>' in page
    for banned in ("http://", "https://", "<script", "src="):
        assert banned not in page
    assert "prefers-color-scheme:dark" in page
    assert "It is not a statement that the release is safe." in page


def test_hostile_text_in_evidence_is_escaped(release):
    hostile = json.dumps(
        {
            "schema_version": 1,
            "tool": "<script>alert(1)</script>",
            "verdict": "FAIL",
            "findings": [{"code": "<b>X</b>", "severity": "high", "subject": "a|b", "message": "<img src=x onerror=1> | pipe"}],
        }
    )
    decision = release("checks:\n  - id: c\n    files: evidence/h.json\n", {"h.json": hostile})
    page = to_html(decision)
    assert "<script>alert" not in page and "<img" not in page and "<b>X</b>" not in page
    assert "&lt;img src=x onerror=1&gt;" in page
    assert "\\| pipe" in to_markdown(decision)
    ET.fromstring(to_junit(decision).split("\n", 1)[1])


def test_reports_do_not_carry_recorded_values(release):
    decision = release("checks:\n  - id: o\n    files: evidence/*.json\n", {"a.json": "statewitness-collateral.json", "b.json": "statewitness-error-ignored.json"})
    for text in (to_text(decision), to_json(decision), to_markdown(decision), to_junit(decision), to_html(decision)):
        assert "refunded_cents" not in text
        assert "customer_id" not in text
        assert "total_cents" not in text


def test_pass_and_incomplete_headers(release):
    passed = release("checks:\n  - id: o\n    files: evidence/a.json\n", {"a.json": "statewitness-honest.json"})
    assert to_markdown(passed).startswith("## ✅ GateWitness: PASS")
    assert "Waivers" not in to_text(passed)
    assert 'class="verdict PASS"' in to_html(passed)
    assert "unnamed release" in to_html(passed)
    root = ET.fromstring(to_junit(passed).split("\n", 1)[1])
    assert (root.attrib["failures"], root.attrib["errors"]) == ("0", "0")


def test_waiver_states_in_text(release):
    policy = """
checks:
  - id: p
    files: evidence/gw.json
waivers:
  - {check: p, code: UNUSED_GRANT, subject: delete_customer, reason: r, owner: a, expires: 2029-01-01}
  - {check: p, code: STALE_GRANT, reason: r, owner: b, expires: 2026-11-18}
"""
    text = to_text(release(policy, {"gw.json": "grantwitness-no-allowlist.json"}))
    assert "IGNORED. It runs to 2029-01-01" in text
    assert "p / STALE_GRANT: matched no finding. Remove it." in text
    assert "The waiver by a is ignored" in text


def test_expires_today_wording(release):
    policy = """
checks:
  - id: p
    files: evidence/gw.json
waivers:
  - {check: p, code: UNUSED_GRANT, subject: delete_customer, reason: r, owner: a, expires: 2026-11-18}
"""
    decision = release(policy, {"gw.json": "grantwitness-no-allowlist.json"})
    assert decision.verdict == "PASS"
    assert "(expires today)" in to_text(decision)
    assert evaluate(load_policy(release.root / "gatewitness.yaml"), now=NOW).verdict == "PASS"
