# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""A run that gives no answer is not a failure claim, and a log that lost records is said so."""
import json

import pytest

from agent_release_witness.events import Completeness
from conftest import BEFORE, REFUND_1, after_refund, agent_cmd, judged
from statewitness import Verdict, build_spec, load_spec, watch
from statewitness.cli import main
from statewitness.evidence import CallList, ToolCall
from statewitness.report import to_html, to_json, to_junit, to_markdown, to_text
from statewitness.runner import evaluate_claim, run_command
from statewitness.spec import SpecError


def add_to_spec(shop, text):
    spec = shop / "spec.yaml"
    spec.write_text(spec.read_text(encoding="utf-8") + text, encoding="utf-8")


def marked(shop, extra=""):
    add_to_spec(shop, "claim:\n  stdout_regex: '^RESULT: OK$'\n  failure_regex: '^RESULT: ERROR$'\n" + extra)
    return load_spec(shop / "spec.yaml")


# --- the claim ----------------------------------------------------------------


def test_success_and_a_declared_failure_marker_are_still_claims(shop):
    spec = marked(shop)
    assert evaluate_claim(spec, 0, "RESULT: OK\n")[0] is True
    assert evaluate_claim(spec, 1, "RESULT: ERROR\n")[0] is False


def test_neither_marker_means_no_claim(shop):
    spec = marked(shop)
    claimed, detail = evaluate_claim(spec, 0, "the agent printed nothing useful\n")
    assert claimed is None and "no success or failure marker" in detail


def test_without_a_failure_marker_nothing_changes(shop):
    add_to_spec(shop, "claim:\n  stdout_regex: '^RESULT: OK$'\n")
    spec = load_spec(shop / "spec.yaml")
    assert evaluate_claim(spec, 0, "nothing\n")[0] is False


def test_a_failure_marker_in_a_json_file(shop):
    add_to_spec(shop, "claim:\n  file: report.json\n  field: result.status\n  equals: done\n  failure_equals: error\n")
    spec = load_spec(shop / "spec.yaml")
    assert evaluate_claim(spec, 0, "")[0] is None  # no file yet
    (shop / "report.json").write_text('{"result": {"status": "error"}}', encoding="utf-8")
    assert evaluate_claim(spec, 0, "")[0] is False
    (shop / "report.json").write_text('{"result": {"status": "running"}}', encoding="utf-8")
    assert evaluate_claim(spec, 0, "")[0] is None
    (shop / "report.json").write_text('{"result": {"status": "done"}}', encoding="utf-8")
    assert evaluate_claim(spec, 0, "")[0] is True


def test_failure_keys_are_validated():
    base = {"state": {"db": {"sqlite": "x.db"}}}
    with pytest.raises(SpecError, match="failure_equals needs file"):
        build_spec({**base, "claim": {"failure_equals": "x"}})
    with pytest.raises(SpecError, match="failure_regex must be a valid regular expression"):
        build_spec({**base, "claim": {"failure_regex": "("}})


# --- the run ------------------------------------------------------------------


def test_a_timed_out_run_is_no_claim_when_the_spec_declares_a_failure_marker(shop):
    spec = marked(shop)
    result = run_command(spec, agent_cmd(shop, "slow"), echo=False, timeout=1)
    assert result.claimed_success is None and "timed out after 1 s" in result.claim_detail
    assert result.verdict is Verdict.NO_CLAIM and result.exit_code == 4


def test_a_run_with_no_status_line_is_no_claim_and_keeps_the_state_facts(shop, capsys):
    # The agent changes the order, writes a refund row for it, then prints no status line.
    add_to_spec(shop, "claim:\n  stdout_regex: '^NEVER PRINTED$'\n  failure_regex: '^ALSO NEVER$'\n")
    code = main(["run", str(shop / "spec.yaml"), "--quiet", "--no-color", "--", *agent_cmd(shop, "good")])
    out = capsys.readouterr().out
    assert code == 4
    assert "NO_CLAIM" in out and "agent said   NO CLAIM" in out
    assert "state facts  required changes present: 2 of 2; changes found in state:" in out


def test_check_accepts_claim_none(shop, tmp_path, capsys):
    before = tmp_path / "before.json"
    assert main(["snapshot", str(shop / "spec.yaml"), "-o", str(before)]) == 0
    assert main(["check", str(shop / "spec.yaml"), "--before", str(before), "--claim", "none", "--no-color"]) == 4
    assert "NO_CLAIM" in capsys.readouterr().out


def test_the_python_api_can_record_no_answer(shop):
    with watch(shop / "spec.yaml") as run:
        run.claim(None)
    assert run.result.verdict is Verdict.NO_CLAIM and run.result.claimed_success is None
    with pytest.raises(TypeError):
        with watch(shop / "spec.yaml") as other:
            other.claim("nothing")


# --- the verdict and its reports ------------------------------------------------


def test_no_claim_shows_the_state_facts_in_every_format():
    # Work done, a row left behind: with no claim there is nothing to call a lie, but the facts stay visible.
    result = judged(REFUND_1, BEFORE, after_refund(1, 2), claimed=None)
    assert result.verdict is Verdict.NO_CLAIM and result.exit_code == 4 and not result.verified
    assert result.required_met == 2 and result.required_total == 2 and result.changes_found >= 2
    assert "required changes present: 2 of 2" in to_text(result)
    assert "State facts" in to_markdown(result) and "No claim" in to_html(result)
    data = json.loads(to_json(result))
    assert data["verdict"] == "NO_CLAIM" and data["claimed_success"] is None and data["exit_code"] == 4
    assert data["checks"] and data["changes"]
    junit = to_junit(result)
    assert "failure" in junit and "no undeclared changes" in junit  # still not a pass, state still reported


def test_no_claim_with_nothing_changed_is_still_no_claim():
    result = judged(REFUND_1, BEFORE, BEFORE, claimed=None)
    assert result.verdict is Verdict.NO_CLAIM and result.required_met == 0


# --- a call log that lost records ------------------------------------------------


def calls_with(status, reasons=()):
    comp = Completeness(status=status, reasons=list(reasons))
    return CallList([ToolCall("refund", {"order": 1}, ok=True)], comp)


def test_an_incomplete_call_log_never_changes_the_verdict_but_says_so():
    whole = judged(REFUND_1, BEFORE, BEFORE, claimed=True, calls=calls_with("complete"))
    cut = judged(REFUND_1, BEFORE, BEFORE, claimed=True, calls=calls_with("incomplete", ["no session_end"]))
    assert cut.verdict is whole.verdict is Verdict.FALSE_SUCCESS
    assert [c.cause_code for c in cut.checks] == [c.cause_code for c in whole.checks]
    caused = [c for c in cut.checks if c.cause]
    assert caused and all("call log is incomplete" in c.cause for c in caused)
    assert not any("incomplete" in (c.cause or "") for c in whole.checks)
    assert any("tool-call log is incomplete" in w and "no session_end" in w for w in cut.warnings)
    assert "tool-call log is incomplete" in to_text(cut) and "tool-call log is incomplete" in to_markdown(cut)
    assert "tool-call log is incomplete" in to_html(cut)
    assert json.loads(to_json(cut))["call_log_completeness"]["status"] == "incomplete"


def test_an_older_call_log_changes_nothing():
    old = judged(REFUND_1, BEFORE, BEFORE, claimed=True, calls=calls_with("unknown", ["an older call log"]))
    assert not any("incomplete" in w for w in old.warnings)
    assert not any("incomplete" in (c.cause or "") for c in old.checks)
