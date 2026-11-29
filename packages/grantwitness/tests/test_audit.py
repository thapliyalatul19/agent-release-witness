# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
import pytest
import yaml

from grantwitness import audit
from grantwitness.audit import CODES, AuditError, suggest_policy
from grantwitness.policy import build_policy

from conftest import call, catalog, tool


def codes(report):
    return [(f.code, f.tool, f.severity) for f in report.findings]


def busy(n=20, name="get_order"):
    """Enough calls that the low-evidence note stays quiet."""
    return [call(name, line=i, order_id=i) for i in range(1, n + 1)]


# --- no allowlist: the catalog is the grant ----------------------------------


def test_unused_tools_are_ranked_by_risk(shop_catalog):
    report = audit(shop_catalog, busy())
    assert codes(report) == [
        ("UNUSED_GRANT", "delete_customer", "high"),
        ("UNUSED_GRANT", "legacy_sync", "medium"),
        ("UNUSED_GRANT", "refund_order", "medium"),
    ]
    assert report.verdict == "FAIL" and report.exit_code == 1
    assert [f.gates for f in report.findings] == [True, False, False]
    assert "offered to the agent" in report.findings[0].message
    assert report.summary["held"] == 4 and report.summary["used"] == 1 and report.summary["offered"] == 4


def test_everything_used_passes(shop_catalog):
    calls = busy() + [call("refund_order"), call("delete_customer"), call("legacy_sync")]
    report = audit(shop_catalog, calls)
    assert report.findings == [] and report.verdict == "PASS" and report.exit_code == 0


def test_unused_read_only_tool_does_not_fail_even_when_strict():
    report = audit(catalog(tool("a", readOnlyHint=True), tool("b", readOnlyHint=True)), busy(name="a"), strict=True)
    assert codes(report) == [("UNUSED_GRANT", "b", "low")] and report.verdict == "PASS"
    assert "1 lower finding" in report.headline


def test_strict_makes_medium_fail():
    cat = catalog(tool("a", readOnlyHint=True), tool("b"))
    assert audit(cat, busy(name="a")).verdict == "PASS"
    strict = audit(cat, busy(name="a"), strict=True)
    assert strict.verdict == "FAIL" and strict.findings[0].gates


def test_call_to_a_tool_the_server_does_not_offer(shop_catalog):
    report = audit(shop_catalog, busy() + [call("drop_database", line=30), call("drop_database", line=31)])
    finding = report.by_code("UNLISTED_CALL")[0]
    assert (finding.tool, finding.severity, finding.gates) == ("drop_database", "high", True)
    assert "2 times" in finding.message and "run.jsonl:30, run.jsonl:31" in finding.detail[0]
    assert [r.status for r in report.rows if r.tool.name == "drop_database"] == ["called, not offered"]


def test_failed_calls_still_count_as_use(shop_catalog):
    report = audit(shop_catalog, busy() + [call("delete_customer", ok=False), call("delete_customer", ok=None)])
    row = next(r for r in report.rows if r.tool.name == "delete_customer")
    assert (row.calls, row.ok, row.errors, row.status) == (2, 0, 1, "used")
    assert report.summary["failed_calls"] == 1
    assert not [f for f in report.findings if f.tool == "delete_customer"]


# --- with an allowlist -------------------------------------------------------


def test_every_finding_code_in_one_audit(shop_catalog):
    policy = build_policy(
        {
            "grant": ["get_order", "delete_customer", "issue_credit"],
            "limits": {"refund_order": {"amount_cents": {"max": 100}}},
        }
    )
    calls = busy() + [call("refund_order", line=40, amount_cents=500), call("made_up", line=41)]
    report = audit(shop_catalog, calls, policy)
    assert codes(report) == [
        ("UNGRANTED_CALL", "refund_order", "high"),
        ("UNLISTED_CALL", "made_up", "high"),
        ("LIMIT_EXCEEDED", "refund_order", "high"),
        ("UNUSED_GRANT", "delete_customer", "high"),
        ("EXPOSED_UNGRANTED", "legacy_sync", "medium"),
        ("STALE_GRANT", "issue_credit", "low"),
    ]
    # LIMIT_UNCHECKABLE needs a redacted or incomparable call (test_limit_uncheckable.py); CAPTURE_INCOMPLETE
    # needs a log known to be incomplete (test_capture_incomplete.py). The test of codes is changed for the new code only.
    assert {f.code for f in report.findings} == set(CODES) - {"LIMIT_UNCHECKABLE", "CAPTURE_INCOMPLETE"}
    assert report.summary == {
        "offered": 4,
        "held": 2,
        "used": 3,
        "calls": 22,
        "failed_calls": 0,
        "logs": 1,
        "limit_checks": 1,
        "limit_checks_unchecked": 0,
        "high": 4,
        "medium": 1,
        "low": 1,
    }
    assert "4 findings fail the gate" in report.headline


def test_granted_wording_and_glob_grant(shop_catalog):
    report = audit(shop_catalog, busy(), build_policy({"grant": ["*_order"]}))
    assert codes(report) == [
        ("UNUSED_GRANT", "refund_order", "medium"),
        ("EXPOSED_UNGRANTED", "delete_customer", "medium"),
        ("EXPOSED_UNGRANTED", "legacy_sync", "medium"),
    ]
    assert "is granted and was never called in 20 calls" in report.findings[0].message
    assert report.verdict == "PASS"


def test_exposed_read_only_tool_is_low():
    cat = catalog(tool("a", readOnlyHint=True), tool("b", readOnlyHint=True))
    report = audit(cat, busy(name="a"), build_policy({"grant": ["a"]}))
    assert codes(report) == [("EXPOSED_UNGRANTED", "b", "low")]


def test_accept_unused_silences_one_grant(shop_catalog):
    policy = build_policy({"grant": ["get_order", "delete_customer"], "accept_unused": ["delete_*"]})
    report = audit(shop_catalog, busy(), policy)
    assert not report.by_code("UNUSED_GRANT")
    assert next(r for r in report.rows if r.tool.name == "delete_customer").status == "unused, accepted"


def test_risk_override_raises_and_lowers(shop_catalog):
    policy = build_policy({"risk": {"legacy_sync": "high", "delete_customer": "low"}})
    report = audit(shop_catalog, busy() + [call("refund_order")], policy)
    assert codes(report) == [("UNUSED_GRANT", "legacy_sync", "high"), ("UNUSED_GRANT", "delete_customer", "low")]
    assert "marked high by the policy file" in report.findings[0].detail[0]


def test_stale_grant_glob_that_matches_nothing(shop_catalog):
    report = audit(shop_catalog, busy(), build_policy({"grant": ["get_order", "billing_*"]}))
    assert ("STALE_GRANT", "billing_*", "low") in codes(report)


def test_limit_findings_group_by_tool_argument_and_rule(shop_catalog):
    policy = build_policy({"limits": {"refund_order": {"amount_cents": {"max": 100}, "order_id": {"min": 1}}}})
    calls = busy() + [
        call("refund_order", line=n, ok=(n != 32), amount_cents=1000 + n, order_id=0 if n == 30 else 5)
        for n in range(30, 35)
    ]
    report = audit(shop_catalog, calls + [call("delete_customer"), call("legacy_sync")], policy)
    found = report.by_code("LIMIT_EXCEEDED")
    assert [f.message for f in found] == [
        "`refund_order` was called 5 times outside a limit: `amount_cents` breaks max: 100.",
        "`refund_order` was called 1 time outside a limit: `order_id` breaks min: 1.",
    ]
    assert found[0].detail == [
        "run.jsonl:30  amount_cents=1030",
        "run.jsonl:31  amount_cents=1031",
        "run.jsonl:32  amount_cents=1032 (the call failed)",
        "and 2 more",
    ]


def test_redact_hides_values_and_observed_ranges(shop_catalog):
    policy = build_policy({"limits": {"refund_order": {"note": {"max_length": 3}, "amount_cents": {"max": 1}}}})
    calls = busy() + [call("refund_order", amount_cents=98765, note="secret words")]
    report = audit(shop_catalog, calls, policy, redact=True)
    text = " ".join(line for f in report.findings for line in f.detail)
    assert "98765" not in text and "secret" not in text
    assert "amount_cents=<int>" in text and "note=<str, 12 chars>" in text
    assert report.observed == {}


def test_calls_recorded_without_values_skip_limit_checks(shop_catalog):
    policy = build_policy({"limits": {"refund_order": {"amount_cents": {"max": 1}}}})
    hidden = call("refund_order", amount_cents=None)
    hidden.redacted = True
    report = audit(shop_catalog, busy() + [hidden], policy)
    assert not report.by_code("LIMIT_EXCEEDED")
    assert any("without argument values" in w for w in report.warnings)


# --- no catalog --------------------------------------------------------------


def test_allowlist_without_a_catalog():
    policy = build_policy({"grant": ["get_order", "refund_order", "report_*"]})
    report = audit(None, busy() + [call("send_email")], policy)
    assert codes(report) == [("UNGRANTED_CALL", "send_email", "high"), ("UNUSED_GRANT", "refund_order", "medium")]
    assert report.summary["offered"] is None and report.summary["held"] == 2


def test_no_catalog_and_no_allowlist_is_an_error():
    with pytest.raises(AuditError, match="--catalog"):
        audit(None, busy())
    with pytest.raises(AuditError):
        audit(None, busy(), build_policy({"limits": {"a": {"b": {"max": 1}}}}))


# --- evidence ----------------------------------------------------------------


def test_no_calls_is_inconclusive_with_no_findings(shop_catalog):
    report = audit(shop_catalog, [], build_policy({"grant": ["nothing_here"]}))
    assert report.verdict == "INCONCLUSIVE" and report.exit_code == 2 and report.findings == []
    assert "No calls were recorded" in report.headline


def test_low_evidence_note(shop_catalog):
    few = audit(shop_catalog, busy(19), logs=2)
    assert any("Only 19 calls in 2 logs" in w for w in few.warnings)
    assert not audit(shop_catalog, busy(20)).warnings


def test_passed_in_warnings_are_kept(shop_catalog):
    assert audit(shop_catalog, busy(), warnings=["3 record(s) skipped"]).warnings == ["3 record(s) skipped"]


def test_agent_name_order(shop_catalog):
    policy = build_policy({"agent": "from-policy"})
    assert audit(shop_catalog, busy(), policy).agent == "from-policy"
    assert audit(shop_catalog, busy(), policy, agent="from-flag").agent == "from-flag"
    assert audit(shop_catalog, busy()).agent == "agent"


def test_to_dict_is_stable(shop_catalog):
    data = audit(shop_catalog, busy(), catalog_source="the call logs").to_dict()
    assert data["tool"] == "grantwitness" and data["verdict"] == "FAIL" and data["exit_code"] == 1
    assert set(data["findings"][0]) == {"code", "severity", "tool", "message", "detail", "gates"}
    assert set(data["tools"][0]) == {
        "tool", "risk", "severity", "risk_note", "offered", "granted", "calls", "ok", "errors", "last_used", "status",
    }


# --- suggested allowlist -----------------------------------------------------


def test_suggestion_grants_only_what_was_used_and_loads_as_a_policy(shop_catalog):
    policy = build_policy(
        {
            "agent": "bot",
            "grant": ["get_order", "delete_customer", "legacy_sync"],
            "accept_unused": ["legacy_sync"],
            "limits": {"refund_order": {"amount_cents": {"max": 100}}},
            "risk": {"legacy_sync": "low"},
        }
    )
    calls = busy() + [call("refund_order", amount_cents=50), call("refund_order", amount_cents=70)]
    text = suggest_policy(audit(shop_catalog, calls, policy))
    loaded = build_policy(yaml.safe_load(text))
    assert loaded.agent == "bot" and loaded.grant == ["get_order", "legacy_sync"]
    assert loaded.limits == policy.limits and loaded.risk == policy.risk and loaded.accept_unused == ["legacy_sync"]
    assert "#  - refund_order  (2 calls, called, not granted)" in text
    assert "#  - delete_customer  (destructive)" in text
    assert "#   get_order.order_id: 1 to 20" in text


def test_adopting_the_suggestion_clears_unused_and_ungranted(shop_catalog):
    calls = busy() + [call("refund_order", amount_cents=50)]
    first = audit(shop_catalog, calls)
    adopted = build_policy(yaml.safe_load(suggest_policy(first)))
    second = audit(shop_catalog, calls, adopted)
    assert {f.code for f in second.findings} == {"EXPOSED_UNGRANTED"} and second.verdict == "PASS"


def test_suggestion_with_no_used_tool_and_odd_names():
    cat = catalog(tool("a b"), tool("9lives"))
    text = suggest_policy(audit(cat, [call("other")]))
    assert yaml.safe_load(text)["grant"] == []
    text = suggest_policy(audit(cat, [call("a b"), call("9lives")]))
    assert yaml.safe_load(text)["grant"] == ["9lives", "a b"]
