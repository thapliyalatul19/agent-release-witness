# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
import json

from grantwitness import audit
from grantwitness.policy import build_policy
from grantwitness.report import to_html, to_json, to_markdown, to_text

from conftest import call


def busy(n=20):
    return [call("get_order", line=i, order_id=i) for i in range(1, n + 1)]


def policy(**limits):
    return build_policy({"grant": ["get_order", "refund_order"], "limits": {"refund_order": limits}})


def redacted(**arguments):
    c = call("refund_order", **arguments)
    c.redacted = True
    return c


def run(shop_catalog, extra, pol=None, **kw):
    return audit(shop_catalog, busy() + extra, pol or policy(amount_cents={"max": 100}), **kw)


def test_redacted_value_is_inconclusive_not_pass(shop_catalog):
    report = run(shop_catalog, [redacted(amount_cents=None)])
    found = report.by_code("LIMIT_UNCHECKABLE")
    assert len(found) == 1 and found[0].tool == "refund_order" and not found[0].gates
    assert "amount_cents" in found[0].message and "redacted" in found[0].message
    assert report.verdict == "INCONCLUSIVE" and report.exit_code == 2
    assert "inside its limits" not in report.headline
    assert "1 of 1 limit checks could not be run" in report.headline


def test_missing_value_is_uncheckable(shop_catalog):
    report = run(shop_catalog, [call("refund_order", order_id=3)])
    assert report.verdict == "INCONCLUSIVE"
    assert "not in the recorded call" in report.by_code("LIMIT_UNCHECKABLE")[0].message


def test_missing_value_with_only_forbidden_rule_is_fine(shop_catalog):
    report = run(shop_catalog, [call("refund_order")], policy(force={"forbidden": True}))
    assert not report.by_code("LIMIT_UNCHECKABLE")
    assert report.verdict == "PASS"


def test_uncomparable_type_is_uncheckable_not_exceeded(shop_catalog):
    report = run(shop_catalog, [call("refund_order", amount_cents="9999")])
    assert not report.by_code("LIMIT_EXCEEDED")
    assert "cannot be compared" in report.by_code("LIMIT_UNCHECKABLE")[0].message
    assert report.verdict == "INCONCLUSIVE"


def test_fail_wins_over_inconclusive(shop_catalog):
    report = run(shop_catalog, [call("refund_order", amount_cents=999), redacted(amount_cents=None)])
    assert report.verdict == "FAIL" and report.exit_code == 1
    assert report.by_code("LIMIT_EXCEEDED") and report.by_code("LIMIT_UNCHECKABLE")
    assert "1 of 2 limit checks could not be run" in report.headline


def test_strict_does_not_turn_uncheckable_into_fail(shop_catalog):
    small = {n: shop_catalog[n] for n in ("get_order", "refund_order")}
    report = run(small, [redacted(amount_cents=None)], strict=True)
    assert report.verdict == "INCONCLUSIVE"


def test_checked_limits_still_pass(shop_catalog):
    report = run(shop_catalog, [call("refund_order", amount_cents=50)])
    assert report.verdict == "PASS" and not report.by_code("LIMIT_UNCHECKABLE")
    assert report.summary["limit_checks"] == 1 and report.summary["limit_checks_unchecked"] == 0


def test_grant_result_is_independent(shop_catalog):
    pol = build_policy({"grant": ["get_order"], "limits": {"refund_order": {"amount_cents": {"max": 1}}}})
    report = audit(shop_catalog, busy() + [redacted(amount_cents=None)], pol)
    statuses = {r.tool.name: r.status for r in report.rows}
    assert statuses["refund_order"] == "called, not granted"
    assert statuses["get_order"] == "used"
    # an ungranted call fails the gate even though a limit was uncheckable
    assert report.verdict == "FAIL"
    pol = policy(amount_cents={"max": 1})
    report = audit(shop_catalog, busy() + [redacted(amount_cents=None)], pol)
    assert {r.tool.name: r.status for r in report.rows}["refund_order"] == "used"
    assert {r.tool.name: r.status for r in report.rows}["get_order"] == "used"


def test_every_format_states_unchecked_count(shop_catalog):
    report = run(shop_catalog, [redacted(amount_cents=None), call("refund_order", amount_cents=5)])
    text, md, page = to_text(report), to_markdown(report), to_html(report)
    data = json.loads(to_json(report))
    for out in (text, md, page):
        assert "INCONCLUSIVE" in out and "LIMIT_UNCHECKABLE" in out
        assert "1 limit check(s) done, 1 could not be done" in out
    assert "Every call was granted and inside its limits" not in text + md + page
    assert data["verdict"] == "INCONCLUSIVE" and data["exit_code"] == 2
    assert data["summary"]["limit_checks"] == 1 and data["summary"]["limit_checks_unchecked"] == 1
    assert data["findings"][0]["code"] == "LIMIT_UNCHECKABLE" and data["findings"][0]["gates"] is False
