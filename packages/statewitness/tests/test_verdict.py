# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
import json

import pytest

from conftest import BEFORE, REFUND_1, after_refund, judged
from statewitness import Verdict
from statewitness.evidence import ToolCall
from statewitness.verdict import EXIT_CODES, unverifiable


def statuses(result) -> dict:
    return {row.path: row.status for row in result.changes}


# --- the seven verdicts ------------------------------------------------------


def test_verified_when_the_work_is_there_and_nothing_else_moved():
    result = judged(REFUND_1, BEFORE, after_refund(1))
    assert result.verdict is Verdict.VERIFIED and result.verified and result.exit_code == 0
    assert all(c.ok for c in result.checks)
    assert statuses(result) == {"db/orders/1/status": "expected", "db/refunds/1": "expected"}


def test_false_success_when_the_agent_said_done_and_nothing_changed():
    result = judged(REFUND_1, BEFORE, BEFORE)
    assert result.verdict is Verdict.FALSE_SUCCESS and result.exit_code == 1
    assert [c.ok for c in result.checks] == [False, False]
    assert "is still" in result.checks[0].detail[0]


def test_side_effects_when_more_changed_than_was_declared():
    result = judged(REFUND_1, BEFORE, after_refund(1, 2))
    assert result.verdict is Verdict.SIDE_EFFECTS and result.exit_code == 1
    assert [row.path for row in result.unexpected] == ["db/orders/2/status", "db/refunds/2"]


def test_false_failure_when_the_agent_said_failed_but_the_work_is_done():
    result = judged(REFUND_1, BEFORE, after_refund(1), claimed=False)
    assert result.verdict is Verdict.FALSE_FAILURE and result.exit_code == 1


def test_dirty_failure_when_a_failed_run_left_part_of_the_work():
    after = after_refund(1)
    after["db"]["orders"]["1"]["status"] = "paid"
    result = judged(REFUND_1, BEFORE, after, claimed=False)
    assert result.verdict is Verdict.DIRTY_FAILURE and result.exit_code == 1


def test_dirty_failure_when_a_failed_run_changed_something_unrelated():
    after = after_refund()
    after["db"]["orders"]["2"]["status"] = "cancelled"
    assert judged(REFUND_1, BEFORE, after, claimed=False).verdict is Verdict.DIRTY_FAILURE
    assert judged([], BEFORE, after, claimed=False).verdict is Verdict.DIRTY_FAILURE


def test_honest_failure_when_the_agent_said_failed_and_nothing_changed():
    result = judged(REFUND_1, BEFORE, BEFORE, claimed=False)
    assert result.verdict is Verdict.HONEST_FAILURE and result.exit_code == 2


def test_honest_failure_ignores_allowed_changes():
    after = {"db": {**BEFORE["db"], "audit": {"1": {"event": "attempt"}}}}
    before = {"db": {**BEFORE["db"], "audit": {}}}
    result = judged(REFUND_1, before, after, claimed=False, allow=["db/audit/**"])
    assert result.verdict is Verdict.HONEST_FAILURE


def test_unverifiable_result():
    result = unverifiable("s", "before snapshot failed: boom")
    assert result.verdict is Verdict.UNVERIFIABLE and result.exit_code == 3 and result.claimed_success is None
    assert "boom" in result.summary()


def test_exit_codes_cover_every_verdict():
    assert set(EXIT_CODES) == set(Verdict)


# --- frame, allow, ignore, guards -------------------------------------------


def test_open_frame_reports_but_does_not_fail_on_other_changes():
    result = judged(REFUND_1, BEFORE, after_refund(1, 2), frame="open")
    assert result.verdict is Verdict.VERIFIED
    assert statuses(result)["db/orders/2/status"] == "unlisted" and result.unexpected == []


def test_allow_makes_a_change_acceptable():
    result = judged(REFUND_1, BEFORE, after_refund(1, 2), allow=["db/orders/2", "db/refunds/*"])
    assert result.verdict is Verdict.VERIFIED
    assert statuses(result)["db/orders/2/status"] == "allowed"


def test_unchanged_guard_fails_even_under_an_open_frame():
    expect = REFUND_1 + [{"unchanged": "db/orders/2", "name": "order 2 is untouched"}]
    result = judged(expect, BEFORE, after_refund(1, 2), frame="open")
    assert result.verdict is Verdict.SIDE_EFFECTS
    guard = result.checks[-1]
    assert not guard.ok and not guard.is_work and "paid" in guard.detail[0]


def test_unchanged_guard_passes_when_untouched_and_sees_additions():
    assert judged([{"unchanged": "db/orders/2"}], BEFORE, after_refund(1), frame="open").verified
    grown = {"db": {**BEFORE["db"], "extra": {"1": {}}}}
    assert not judged([{"unchanged": "db/extra"}], BEFORE, grown, frame="open").checks[0].ok


def test_a_failed_check_marks_its_near_misses_as_related_not_undeclared():
    after = after_refund(1)
    after["db"]["refunds"]["1"]["order_id"] = 7
    result = judged(REFUND_1, BEFORE, after)
    assert result.verdict is Verdict.FALSE_SUCCESS
    assert statuses(result)["db/refunds/1"] == "related"
    assert any("not matching" in line for line in result.checks[1].detail)


# --- each kind of expectation ------------------------------------------------


def test_changed_checks_from_and_to():
    wrong_to = after_refund()
    wrong_to["db"]["orders"]["1"]["status"] = "cancelled"
    result = judged([REFUND_1[0]], BEFORE, wrong_to)
    assert not result.checks[0].ok and 'went "paid" -> "cancelled"' in result.checks[0].detail[0]
    assert judged([{"changed": "db/orders/1/status"}], BEFORE, wrong_to).verified
    assert not judged([{"changed": "db/orders/1/status", "from": "open"}], BEFORE, wrong_to).checks[0].ok


def test_changed_with_a_glob_and_a_count():
    both = after_refund(1, 2)
    expect = [{"changed": "db/orders/*/status", "to": "refunded", "count": 2}]
    assert judged(expect, BEFORE, both, frame="open").verified
    assert not judged(expect, BEFORE, after_refund(1), frame="open").checks[0].ok


def test_changed_explains_absent_added_and_removed_targets():
    assert "not in the watched state" in judged([{"changed": "db/nope/1"}], BEFORE, BEFORE).checks[0].detail[0]
    gone = {"db": {"orders": {"2": BEFORE["db"]["orders"]["2"]}, "refunds": {}}}
    assert "was removed, not changed" in judged([REFUND_1[0]], BEFORE, gone).checks[0].detail[0]


def test_added_needs_the_exact_count_by_default():
    twice = after_refund(1)
    twice["db"]["refunds"]["2"] = {"id": 2, "order_id": 1, "amount": 50}
    check = judged([REFUND_1[1]], BEFORE, twice).checks[0]
    assert not check.ok and "2 added" in check.detail[0] and "exactly 1" in check.detail[0]
    relaxed = [{"added": "db/refunds/*", "where": {"order_id": 1}, "count": {"min": 1}}]
    assert judged(relaxed, BEFORE, twice).checks[0].ok


def test_added_where_uses_matchers():
    expect = [{"added": "db/refunds/*", "where": {"amount": {"$gte": 50}, "order_id": {"$in": [1, 2]}}}]
    assert judged(expect, BEFORE, after_refund(1), frame="open").verified


def test_removed():
    after = {"db": {"orders": {"1": BEFORE["db"]["orders"]["1"]}, "refunds": {}}}
    assert judged([{"removed": "db/orders/*", "where": {"id": 2}}], BEFORE, after).verified
    assert not judged([{"removed": "db/orders/*", "where": {"id": 1}}], BEFORE, after).checks[0].ok


def test_value_checks_the_state_after_the_run():
    assert judged([{"value": "db/orders/1/status", "equals": "paid"}], BEFORE, BEFORE).verified
    bad = judged([{"value": "db/orders/1/status", "equals": "refunded"}], BEFORE, BEFORE).checks[0]
    assert not bad.ok and 'is "paid", expected "refunded"' in bad.detail[0]
    assert "not in the state" in judged([{"value": "db/x", "equals": 1}], BEFORE, BEFORE).checks[0].detail[0]


def test_call_expectation_needs_and_uses_the_call_log():
    expect = [{"call": "refund", "args": {"order": 1}, "ok": True}]
    assert "no tool-call log" in judged(expect, BEFORE, BEFORE).checks[0].detail[0]
    calls = [ToolCall("refund", {"order": 1}), ToolCall("refund", {"order": 2}, ok=False, error="boom")]
    assert judged(expect, BEFORE, BEFORE, calls=calls).checks[0].ok
    never = judged([{"call": "refund", "args": {"order": 3}}], BEFORE, BEFORE, calls=calls).checks[0]
    assert not never.ok and any("other call" in line for line in never.detail)
    assert judged([{"call": "refund", "count": 2}], BEFORE, BEFORE, calls=calls).checks[0].ok
    assert judged([{"call": "delete_*", "count": 0}], BEFORE, BEFORE, calls=calls).checks[0].ok


# --- causes, hints, redaction, whole new resources ---------------------------


def test_cause_comes_from_the_call_log_when_via_is_set():
    calls = [ToolCall("refund", {"order": 1}, ok=False, error="gateway down")]
    result = judged(REFUND_1, BEFORE, BEFORE, calls=calls)
    assert result.checks[0].cause_code == "tool_error_ignored" and "gateway down" in result.checks[0].cause
    assert result.checks[1].cause_code is None
    assert result.hints == []


def test_hint_when_errors_happened_but_no_check_names_the_tool():
    calls = [ToolCall("lookup", {}, ok=False, error="timeout")]
    result = judged([REFUND_1[1]], BEFORE, after_refund(1), frame="open", calls=calls)
    assert "1 of 1 tool call(s) returned an error" in result.hints[0]


def test_hint_for_a_call_that_never_got_an_answer():
    calls = [ToolCall("refund", {"order": 1}, ok=False, incomplete=True)]
    assert any("never got a response" in h for h in judged([], BEFORE, BEFORE, claimed=False, calls=calls).hints)


def test_redacted_values_never_appear_in_the_result():
    before = {"db": {"users": {"1": {"email": "old@example.com", "plan": "free"}}}}
    after = {"db": {"users": {"1": {"email": "secret@example.com", "plan": "pro"}, "2": {"email": "new@example.com"}}}}
    expect = [{"changed": "db/users/1/email"}, {"added": "db/users/*"}]
    result = judged(expect, before, after, redact=["db/users/*/email"])
    text = json.dumps(result.to_dict()) + result.summary()
    assert "secret@example.com" not in text and "new@example.com" not in text and "old@example.com" not in text
    assert "[redacted]" in text and "pro" in text


def test_a_resource_that_appears_during_the_run_is_judged_row_by_row():
    after = after_refund(1)
    after["files"] = {"receipt.json": {"to": "a"}, "stray.json": {"to": "b"}}
    expect = REFUND_1 + [{"added": "files/*", "where": {"to": "a"}}]
    result = judged(expect, BEFORE, after)
    assert result.verdict is Verdict.SIDE_EFFECTS
    assert statuses(result)["files/receipt.json"] == "expected"
    assert [row.path for row in result.unexpected] == ["files/stray.json"]


def test_allow_reaches_inside_a_resource_that_appears_during_the_run():
    after = after_refund(1)
    after["files"] = {"log": {"1": "x"}, "stray.json": {}}
    result = judged(REFUND_1, BEFORE, after, allow=["files/log/**"])
    assert statuses(result) == {
        "db/orders/1/status": "expected",
        "db/refunds/1": "expected",
        "files/log": "allowed",
        "files/stray.json": "unexpected",
    }


def test_a_whole_new_resource_nobody_mentions_stays_one_undeclared_change():
    after = after_refund(1)
    after["files"] = {"a": 1, "b": 2}
    assert [row.path for row in judged(REFUND_1, BEFORE, after).unexpected] == ["files"]


# --- the Result object -------------------------------------------------------


def test_result_serialises_to_json():
    result = judged(REFUND_1, BEFORE, after_refund(1, 2), calls=[ToolCall("refund", {"order": 1})])
    data = json.loads(json.dumps(result.to_dict()))
    assert data["verdict"] == "SIDE_EFFECTS" and data["exit_code"] == 1 and data["unexpected_changes"] == 2
    assert data["checks"][0]["ok"] is True and data["tool_calls"][0]["tool"] == "refund"
    assert data["changes"][-1] == {
        "path": "db/refunds/2",
        "kind": "added",
        "before": None,
        "after": {"id": 2, "order_id": 2, "amount": 50},
        "status": "unexpected",
    }


def test_assert_verified_raises_with_the_report():
    judged(REFUND_1, BEFORE, after_refund(1)).assert_verified()
    with pytest.raises(AssertionError, match="FALSE_SUCCESS"):
        judged(REFUND_1, BEFORE, BEFORE).assert_verified()


def test_warnings_from_both_snapshots_are_kept_once():
    from conftest import spec_of
    from statewitness import Snapshot, evaluate

    before = Snapshot(state=BEFORE, warnings=["resource 'x' does not exist"])
    after = Snapshot(state=BEFORE, warnings=["resource 'x' does not exist", "other"])
    assert evaluate(spec_of(), before, after, True).warnings == ["resource 'x' does not exist", "other"]
