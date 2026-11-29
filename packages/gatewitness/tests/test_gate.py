# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""The decision rules: what blocks, what is incomplete, what a waiver may do."""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

from conftest import NOW
from gatewitness.gate import BLOCKED, INCOMPLETE, PASS, SKIPPED

ONE = """
checks:
  - id: outcome
    kind: statewitness
    files: evidence/sw.json
"""


def gaps(decision):
    return [g.code for r in decision.checks for g in r.gaps]


def test_pass(release):
    decision = release(ONE, {"sw.json": "statewitness-honest.json"})
    assert decision.verdict == PASS
    assert decision.exit_code == 0
    assert decision.headline == "All 1 checks pass."


def test_blocked_on_a_high_finding(release):
    decision = release(ONE, {"sw.json": "statewitness-error-ignored.json"})
    assert decision.verdict == BLOCKED
    assert decision.exit_code == 1
    assert [j.finding.code for j in decision.checks[0].blocking] == ["FALSE_SUCCESS"]


# ------------------------------------------------- evidence that is not there


def test_missing_required_evidence_never_passes(release):
    decision = release(ONE, {})
    assert decision.verdict == INCOMPLETE
    assert decision.exit_code == 2
    assert gaps(decision) == ["MISSING_EVIDENCE"]


def test_optional_check_without_a_file_is_skipped(release):
    policy = ONE + "  - id: cost\n    files: evidence/cost.json\n    required: false\n"
    decision = release(policy, {"sw.json": "statewitness-honest.json"})
    assert decision.verdict == PASS
    assert [r.status for r in decision.checks] == [PASS, SKIPPED]


def test_optional_check_with_a_bad_file_still_blocks(release):
    policy = "checks:\n  - id: outcome\n    files: evidence/sw.json\n    required: false\n"
    assert release(policy, {"sw.json": "statewitness-error-ignored.json"}).verdict == BLOCKED


def test_all_optional_and_nothing_found_is_incomplete(release):
    policy = "checks:\n  - id: cost\n    files: evidence/cost.json\n    required: false\n"
    decision = release(policy, {})
    assert decision.verdict == INCOMPLETE
    assert "No evidence was read" in decision.headline


def test_min_files(release):
    policy = "checks:\n  - id: outcome\n    files: evidence/sw-*.json\n    min_files: 2\n"
    assert release(policy, {"sw-1.json": "statewitness-honest.json"}).verdict == INCOMPLETE
    decision = release(policy, {"sw-1.json": "statewitness-honest.json", "sw-2.json": "statewitness-honest.json"})
    assert decision.verdict == PASS
    assert len(decision.checks[0].files) == 2


def test_unreadable_file(release):
    decision = release(ONE, {"sw.json": "not json at all"})
    assert decision.verdict == INCOMPLETE
    assert gaps(decision) == ["UNREADABLE_EVIDENCE"]


def test_a_passing_file_of_the_wrong_kind_does_not_stand_in(release):
    decision = release(ONE, {"sw.json": "grantwitness-suggested-allowlist.json"})
    assert decision.verdict == INCOMPLETE
    assert gaps(decision) == ["WRONG_KIND"]


def test_inconclusive_evidence(release):
    decision = release("checks:\n  - id: tests\n    files: evidence/t.xml\n", {"t.xml": '<testsuite name="s"/>'})
    assert decision.verdict == INCOMPLETE
    assert gaps(decision) == ["INCONCLUSIVE_EVIDENCE"]


def test_one_bad_file_among_good_ones(release):
    policy = "checks:\n  - id: outcome\n    files: evidence/sw-*.json\n"
    decision = release(policy, {"sw-1.json": "statewitness-honest.json", "sw-2.json": "{broken"})
    assert decision.verdict == INCOMPLETE
    assert len(decision.checks[0].files) == 1


def test_blocked_wins_over_incomplete_and_says_both(release):
    policy = ONE + "  - id: permissions\n    files: evidence/gw.json\n"
    decision = release(policy, {"sw.json": "statewitness-error-ignored.json"})
    assert decision.verdict == BLOCKED
    assert "also lacks usable evidence" in decision.headline


# ------------------------------------------------------------------ staleness


def test_stale_by_its_own_timestamp(release):
    policy = ONE + "    max_age_hours: 24\n"
    # The sample was written on 2026-11-17 around 21:27 UTC.
    fresh = release(policy, {"sw.json": "statewitness-honest.json"}, now=datetime(2026, 11, 18, 12, 0, tzinfo=timezone.utc))
    assert fresh.verdict == PASS
    stale = release(policy, {"sw.json": "statewitness-honest.json"}, now=datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc))
    assert stale.verdict == INCOMPLETE
    assert gaps(stale) == ["STALE_EVIDENCE"]
    assert "its own timestamp" in stale.checks[0].gaps[0].message


def test_stale_by_file_time_and_policy_default(release):
    policy = "max_age_hours: 24\nchecks:\n  - id: mcp\n    files: evidence/cw.json\n"
    decision = release(policy, {"cw.json": "callwitness-fixed.json"}, now=datetime.now(timezone.utc))
    assert decision.verdict == PASS
    old = (datetime.now(timezone.utc) - timedelta(hours=30)).timestamp()
    os.utime(release.root / "evidence" / "cw.json", (old, old))
    decision = release(policy, {}, now=datetime.now(timezone.utc))
    assert gaps(decision) == ["STALE_EVIDENCE"]
    assert "modified time" in decision.checks[0].gaps[0].message


def test_naive_now_is_treated_as_utc(release):
    assert release(ONE + "    max_age_hours: 48\n", {"sw.json": "statewitness-honest.json"}, now=datetime(2026, 11, 18, 12, 0)).verdict == PASS


# ------------------------------------------------------ thresholds, overrides

GRANT = """
checks:
  - id: permissions
    kind: grantwitness
    files: evidence/gw.json
"""


def test_fail_on_medium(release):
    files = {"gw.json": "grantwitness-suggested-allowlist.json", "sw.json": "statewitness-honest-failure.json"}
    assert release(ONE, files).verdict == PASS  # HONEST_FAILURE is medium
    assert release(ONE + "    fail_on: medium\n", files).verdict == BLOCKED
    assert release("fail_on: medium\n" + ONE, files).verdict == BLOCKED


def test_fail_on_low_counts_low_findings(release):
    decision = release(GRANT + "    fail_on: low\n", {"gw.json": "grantwitness-team-allowlist.json"})
    assert len(decision.checks[0].blocking) == 6


def test_severity_override_up_and_down(release):
    up = release(ONE + "    severity: {HONEST_FAILURE: high}\n", {"sw.json": "statewitness-honest-failure.json"})
    assert up.verdict == BLOCKED
    assert up.checks[0].blocking[0].severity == "high"
    down = release(GRANT + "    severity: {UNGRANTED_CALL: low, LIMIT_EXCEEDED: low}\n", {"gw.json": "grantwitness-team-allowlist.json"})
    assert down.verdict == PASS


def test_a_finding_its_own_tool_gated_blocks_at_any_severity(release, tmp_path):
    import json

    from conftest import sample

    data = json.loads(sample("grantwitness-team-allowlist.json").read_text(encoding="utf-8"))
    data["findings"] = [f for f in data["findings"] if f["severity"] == "medium"]
    for f in data["findings"]:
        f["gates"] = True  # what `grantwitness audit --strict` writes
    decision = release(GRANT, {"gw.json": json.dumps(data)})
    assert decision.verdict == BLOCKED
    assert len(decision.checks[0].blocking) == 2


# -------------------------------------------------------------------- waivers

WAIVED = GRANT + """
waivers:
  - check: permissions
    code: UNUSED_GRANT
    subject: {subject}
    reason: Removed in the next release.
    owner: payments-lead
    expires: {expires}
"""


def waived(release, expires="2026-12-01", subject="delete_customer", extra=""):
    policy = extra + WAIVED.format(subject=subject, expires=expires)
    return release(policy, {"gw.json": "grantwitness-no-allowlist.json"})


def test_without_a_waiver_the_grant_blocks(release):
    assert release(GRANT, {"gw.json": "grantwitness-no-allowlist.json"}).verdict == BLOCKED


def test_active_waiver(release):
    decision = waived(release)
    assert decision.verdict == PASS
    assert decision.headline == "All 1 checks pass, with 1 finding waived."
    assert decision.checks[0].waived[0].waiver.owner == "payments-lead"
    assert [(u.state, u.used, u.days_left) for u in decision.waivers] == [("active", 1, 13)]


def test_waiver_is_good_on_its_last_day_and_dead_the_next(release):
    assert waived(release, expires=NOW.date().isoformat()).verdict == PASS
    yesterday = (NOW.date() - timedelta(days=1)).isoformat()
    decision = waived(release, expires=yesterday)
    assert decision.verdict == BLOCKED
    assert decision.waivers[0].state == "expired"
    assert "expired on " + yesterday in decision.checks[0].blocking[0].note


def test_waiver_longer_than_the_limit_is_ignored(release):
    decision = waived(release, expires="2027-06-01")
    assert decision.verdict == BLOCKED
    assert decision.waivers[0].state == "too-long"
    assert "length limit" in decision.checks[0].blocking[0].note
    assert waived(release, expires="2027-06-01", extra="max_waiver_days: 365\n").verdict == PASS
    assert waived(release, expires="2026-12-01", extra="max_waiver_days: 5\n").verdict == BLOCKED


def test_waiver_subject_must_match(release):
    assert waived(release, subject="another_tool").verdict == BLOCKED
    assert waived(release, subject='"delete_*"').verdict == PASS
    assert waived(release, subject='"*"').verdict == PASS


def test_waiver_for_another_code_or_check_does_nothing(release):
    policy = GRANT + ONE.replace("checks:\n", "") + """
waivers:
  - check: outcome
    code: UNUSED_GRANT
    reason: r
    owner: o
    expires: 2026-12-01
  - check: permissions
    code: STALE_GRANT
    reason: r
    owner: o
    expires: 2026-12-01
"""
    decision = release(policy, {"gw.json": "grantwitness-no-allowlist.json", "sw.json": "statewitness-honest.json"})
    assert decision.verdict == BLOCKED
    assert [u.state for u in decision.waivers] == ["unused", "unused"]


def test_a_waiver_cannot_cover_missing_evidence(release):
    policy = ONE + """
waivers:
  - check: outcome
    code: MISSING_EVIDENCE
    reason: We did not run it.
    owner: someone
    expires: 2026-12-01
"""
    decision = release(policy, {})
    assert decision.verdict == INCOMPLETE
    assert decision.waivers[0].state == "unused"


def test_a_waiver_does_not_touch_findings_that_did_not_block(release):
    policy = GRANT + """
waivers:
  - check: permissions
    code: EXPOSED_UNGRANTED
    reason: r
    owner: o
    expires: 2026-12-01
"""
    decision = release(policy, {"gw.json": "grantwitness-team-allowlist.json"})
    assert decision.verdict == BLOCKED
    assert decision.waivers[0].state == "unused"
    assert not decision.checks[0].waived


def test_an_active_waiver_wins_over_an_expired_one(release):
    policy = GRANT + """
waivers:
  - check: permissions
    code: UNUSED_GRANT
    reason: old
    owner: o
    expires: 2026-01-01
  - check: permissions
    code: UNUSED_GRANT
    reason: new
    owner: o
    expires: 2026-12-01
"""
    decision = release(policy, {"gw.json": "grantwitness-no-allowlist.json"})
    assert decision.verdict == PASS
    assert decision.checks[0].waived[0].waiver.reason == "new"


# ---------------------------------------------------------------------- paths


def test_globs_are_recursive_and_files_are_sorted(release):
    policy = "checks:\n  - id: outcome\n    files: ['evidence/**/*.json']\n"
    decision = release(policy, {"b/two.json": "statewitness-honest.json", "a/one.json": "statewitness-honest.json"})
    assert [e.path for e in decision.checks[0].files] == ["evidence/a/one.json", "evidence/b/two.json"]


def test_absolute_paths_and_root(release, tmp_path):
    from gatewitness.gate import evaluate
    from gatewitness.policy import load_policy

    release(ONE, {"sw.json": "statewitness-honest.json"})
    absolute = (tmp_path / "evidence" / "sw.json").as_posix()
    other = tmp_path / "elsewhere"
    other.mkdir()
    (other / "p.yaml").write_text(f"checks:\n  - id: outcome\n    files: '{absolute}'\n", encoding="utf-8")
    assert evaluate(load_policy(other / "p.yaml"), now=NOW).verdict == PASS
    (other / "q.yaml").write_text(ONE, encoding="utf-8")
    assert evaluate(load_policy(other / "q.yaml"), now=NOW).verdict == INCOMPLETE
    assert evaluate(load_policy(other / "q.yaml"), root=tmp_path, now=NOW).verdict == PASS


def test_a_folder_matching_the_glob_is_not_evidence(release):
    (release.root / "evidence" / "sw.json").mkdir(parents=True)
    assert release(ONE, {}).verdict == INCOMPLETE


def test_every_named_file_must_exist(release):
    """Three files named, one present and passing: the check has not seen its evidence."""
    policy = """
checks:
  - id: outcome
    kind: statewitness
    files:
      - evidence/sw-normal.json
      - evidence/sw-fault-a.json
      - evidence/sw-fault-b.json
"""
    decision = release(policy, {"sw-normal.json": "statewitness-honest.json"})
    assert decision.verdict == INCOMPLETE
    assert decision.exit_code == 2
    assert gaps(decision) == ["MISSING_EVIDENCE", "MISSING_EVIDENCE"]
    assert "sw-fault-a.json" in decision.checks[0].gaps[0].message


def test_a_pattern_that_matches_nothing_is_missing_evidence(release):
    policy = "checks:\n  - id: outcome\n    files: [evidence/sw.json, evidence/extra-*.json]\n"
    assert release(policy, {"sw.json": "statewitness-honest.json"}).verdict == INCOMPLETE
    both = {"sw.json": "statewitness-honest.json", "extra-1.json": "statewitness-honest.json"}
    assert release(policy, both).verdict == PASS
