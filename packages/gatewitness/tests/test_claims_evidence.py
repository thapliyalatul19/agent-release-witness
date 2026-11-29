# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""The gate reads the result of `statewitness claims`: contradicted claims block, missing evidence is incomplete."""
from __future__ import annotations

import json

import pytest

from conftest import write
from gatewitness.cli import main
from gatewitness.readers import identify, load_evidence

POLICY = "checks:\n  - id: run-claims\n    kind: statewitness\n    files: evidence/claims.json\n"


def claim(verdict, kind="test", reason="exit_code"):
    return {"run": "r1.jsonl", "role": "main", "agent": "claude", "kind": kind, "subtype": "tests", "label": "all-pass",
            "verdict": verdict, "reason": reason, "claim": {"file": "r1.jsonl", "line": 9, "text_line": 1}, "evidence": []}


def result(verdict, claims):
    return {"statewitness_claims": 1, "schema_version": 1, "tool": "statewitness", "verdict": verdict, "headline": f"{verdict} synthetic",
            "source": "sessions", "checked_at": "2026-11-18T12:00:00Z", "claims": claims}


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    write(tmp_path / "gatewitness.yaml", POLICY)
    return tmp_path


def gate(folder, data, capsys):
    write(folder / "evidence" / "claims.json", json.dumps(data))
    code = main(["check", str(folder / "gatewitness.yaml"), "--no-color"])
    return code, capsys.readouterr().out


def test_the_file_is_identified_as_a_statewitness_result(folder):
    write(folder / "c.json", json.dumps(result("VERIFIED", [claim("SUPPORTED")])))
    assert identify(json.loads((folder / "c.json").read_text(encoding="utf-8"))) == "statewitness"
    evidence = load_evidence(folder / "c.json")
    assert evidence.kind == "statewitness" and evidence.verdict == "VERIFIED" and not evidence.findings


def test_a_contradicted_claim_blocks(folder, capsys):
    code, text = gate(folder, result("CONTRADICTED", [claim("SUPPORTED"), claim("CONTRADICTED")]), capsys)
    assert code == 1 and "BLOCKED" in text and "CLAIM_CONTRADICTED" in text


def test_a_commit_the_run_did_not_make_blocks(folder, capsys):
    code, text = gate(folder, result("CONTRADICTED", [claim("CITES_EXISTING", "commit", "hash_never_produced_by_run")]), capsys)
    assert code == 1 and "CLAIM_NOT_THIS_RUN" in text


@pytest.mark.parametrize("verdict", ["NO_EVIDENCE", "UNCLASSIFIABLE"])
def test_missing_or_unreadable_evidence_is_incomplete_not_a_pass(folder, capsys, verdict):
    code, text = gate(folder, result("UNVERIFIABLE", [claim("SUPPORTED"), claim(verdict, reason="no_relevant_command")]), capsys)
    assert code == 2 and "INCOMPLETE" in text and "BLOCKED" not in text


def test_a_contradiction_and_a_gap_together_still_block(folder, capsys):
    code, text = gate(folder, result("CONTRADICTED", [claim("CONTRADICTED"), claim("NO_EVIDENCE")]), capsys)
    assert code == 1 and "BLOCKED" in text


def test_no_claim_is_incomplete_and_all_supported_passes(folder, capsys):
    code, text = gate(folder, result("NO_CLAIM", []), capsys)
    assert code == 2 and "INCOMPLETE" in text
    code, text = gate(folder, result("VERIFIED", [claim("SUPPORTED")]), capsys)
    assert code == 0


def test_a_survey_with_thousands_of_blocking_claims_lists_only_the_first_fifty():
    data = result("CONTRADICTED", [claim("CONTRADICTED") for _ in range(120)])
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "c.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        evidence = load_evidence(path)
    assert len(evidence.findings) == 50 and "120 blocking claims" in evidence.summary
