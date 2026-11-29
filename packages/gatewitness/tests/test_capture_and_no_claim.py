# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""A cut recording or a run with no answer is incomplete evidence for the gate, never a pass."""

from __future__ import annotations

import json

from conftest import sample
from gatewitness.gate import INCOMPLETE
from gatewitness.model import INCONCLUSIVE

GRANT = """
checks:
  - id: grants
    kind: grantwitness
    files: evidence/gw.json
"""
STATE = """
checks:
  - id: state
    kind: statewitness
    files: evidence/sw.json
"""


def capture_report():
    data = json.loads(sample("grantwitness-suggested-allowlist.json").read_text(encoding="utf-8"))
    data["verdict"] = "INCONCLUSIVE"
    data["findings"] = [
        {"code": "CAPTURE_INCOMPLETE", "severity": "medium", "tool": "events.ndjson",
         "message": "The recording is incomplete.", "detail": [], "gates": False},
    ]
    return json.dumps(data)


def no_claim_report():
    data = json.loads(sample("statewitness-honest.json").read_text(encoding="utf-8"))
    data["verdict"] = "NO_CLAIM"
    data["claimed_success"] = None
    data["exit_code"] = 4
    return json.dumps(data)


def test_a_cut_recording_makes_the_grant_check_incomplete(release):
    decision = release(GRANT, {"gw.json": capture_report()})
    assert decision.verdict == INCOMPLETE and decision.exit_code == 2


def test_no_claim_makes_the_state_check_incomplete_not_a_pass(release):
    decision = release(STATE, {"sw.json": no_claim_report()})
    assert decision.verdict == INCOMPLETE and decision.exit_code == 2


def test_no_claim_reads_as_inconclusive(tmp_path):
    from gatewitness.readers import load_evidence

    path = tmp_path / "sw.json"
    path.write_text(no_claim_report(), encoding="utf-8")
    evidence = load_evidence(path)
    assert evidence.status == INCONCLUSIVE and evidence.verdict == "NO_CLAIM" and evidence.findings == []
