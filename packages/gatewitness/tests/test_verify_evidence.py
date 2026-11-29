# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""The gate reads the result of `statewitness verify`, and says what to do when `check` is given evidence files."""
from __future__ import annotations

import json

import pytest

from conftest import write
from gatewitness.cli import main
from gatewitness.readers import load_evidence

statewitness_cli = pytest.importorskip("statewitness.cli")

POLICY = "checks:\n  - id: claims\n    kind: statewitness\n    files: evidence/verify.json\n"


def make_verify_result(tmp_path, claims):
    """A real result file written by `statewitness verify`."""
    claims_path = tmp_path / "claims.json"
    claims_path.write_text(json.dumps({"claims": claims}), encoding="utf-8")
    out = tmp_path / "evidence" / "verify.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    statewitness_cli.main(["verify", str(claims_path), "--no-color", "--json", str(out)])
    return out


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    write(tmp_path / "gatewitness.yaml", POLICY)
    (tmp_path / "here.txt").write_bytes(b"x")
    return tmp_path


def gate(folder, capsys):
    code = main(["check", str(folder / "gatewitness.yaml"), "--no-color"])
    return code, capsys.readouterr().out


def test_a_false_claim_blocks_the_release(folder, capsys):
    make_verify_result(folder, [{"id": "kept", "file": "here.txt"}, {"id": "made-up", "file": "missing.txt"}])
    capsys.readouterr()
    code, text = gate(folder, capsys)
    assert code == 1 and "BLOCKED" in text and "CLAIM_FALSE" in text and "missing.txt" in text


def test_a_true_claim_made_by_an_earlier_run_blocks_too(folder, capsys):
    evidence = make_verify_result(folder, [{"id": "kept", "file": "here.txt"}])
    data = json.loads(evidence.read_text(encoding="utf-8"))
    data["claims"][0]["result"] = "TRUE_BUT_NOT_THIS_RUN"
    data["verdict"] = "FALSE_CLAIMS"
    evidence.write_text(json.dumps(data), encoding="utf-8")
    capsys.readouterr()
    code, text = gate(folder, capsys)
    assert code == 1 and "CLAIM_NOT_THIS_RUN" in text


def test_a_claim_that_could_not_be_checked_is_incomplete_evidence_not_a_pass(folder, capsys):
    make_verify_result(folder, [{"id": "kept", "file": "here.txt"}, {"id": "later", "command": ["never-run"]}])
    capsys.readouterr()
    code, text = gate(folder, capsys)
    assert code == 2 and "INCOMPLETE" in text and "BLOCKED" not in text


def test_a_false_claim_and_a_gap_together_still_block(folder, capsys):
    make_verify_result(folder, [{"id": "made-up", "file": "missing.txt"}, {"id": "later", "command": ["never-run"]}])
    capsys.readouterr()
    code, text = gate(folder, capsys)
    assert code == 1 and "BLOCKED" in text and "lacks usable evidence" in text


def test_all_true_claims_pass(folder, capsys):
    make_verify_result(folder, [{"id": "kept", "file": "here.txt"}])
    capsys.readouterr()
    code, text = gate(folder, capsys)
    assert code == 0 and "PASS" in text


def test_inspect_reads_a_verify_result(folder, capsys):
    path = make_verify_result(folder, [{"id": "made-up", "file": "missing.txt"}])
    evidence = load_evidence(path)
    assert evidence.kind == "statewitness" and evidence.verdict == "FALSE_CLAIMS"
    assert [f.code for f in evidence.findings] == ["CLAIM_FALSE"] and evidence.generated_at is not None


def test_check_with_evidence_files_after_the_policy_says_exactly_what_to_do(folder, capsys):
    evidence = make_verify_result(folder, [{"id": "kept", "file": "here.txt"}])
    capsys.readouterr()
    code = main(["check", str(folder / "gatewitness.yaml"), str(evidence)])
    err = capsys.readouterr().err
    assert code == 64
    assert "unexpected extra argument" in err and "ONE policy file" in err
    assert "arw gate init FOLDER -o gatewitness.yaml" in err and "arw gate inspect FILE" in err


def test_check_with_an_evidence_file_in_place_of_the_policy_names_the_file_kind(folder, capsys):
    evidence = make_verify_result(folder, [{"id": "kept", "file": "here.txt"}])
    capsys.readouterr()
    code = main(["check", str(evidence)])
    err = capsys.readouterr().err
    assert code == 64
    assert "StateWitness evidence file, not a policy" in err and "arw gate init" in err and "arw gate inspect" in err


def test_a_real_policy_error_is_still_reported_as_before(folder, capsys):
    write(folder / "typo.yaml", "checks:\n  - id: x\n    kind: statewitness\n    files: a.json\n    requried: false\n")
    assert main(["check", str(folder / "typo.yaml")]) == 64
    assert "requried" in capsys.readouterr().err
