# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""A GrantWitness result with uncheckable limits is incomplete evidence, never a pass."""

from __future__ import annotations

import json

from conftest import sample
from gatewitness.gate import BLOCKED, INCOMPLETE
from gatewitness.model import INCONCLUSIVE
from gatewitness.readers import load_evidence

ONE = """
checks:
  - id: grants
    kind: grantwitness
    files: evidence/gw.json
"""


def unchecked_report(verdict="INCONCLUSIVE", extra=()):
    data = json.loads(sample("grantwitness-suggested-allowlist.json").read_text(encoding="utf-8"))
    data["verdict"] = verdict
    data["headline"] = "Not a pass: 1 of 1 limit checks could not be run."
    data["findings"] = [
        {"code": "LIMIT_UNCHECKABLE", "severity": "medium", "tool": "refund_order",
         "message": "A limit on `amount_cents` could not be checked.", "detail": [], "gates": False},
        *extra,
    ]
    return json.dumps(data)


def test_reader_keeps_inconclusive_status(tmp_path):
    path = tmp_path / "gw.json"
    path.write_text(unchecked_report(), encoding="utf-8")
    evidence = load_evidence(path)
    assert evidence.status == INCONCLUSIVE and evidence.verdict == "INCONCLUSIVE"
    assert [f.code for f in evidence.findings] == ["LIMIT_UNCHECKABLE"]


def test_gate_counts_it_as_incomplete(release):
    decision = release(ONE, {"gw.json": unchecked_report()})
    assert decision.verdict == INCOMPLETE and decision.exit_code == 2


def test_fail_still_blocks(release):
    bad = {"code": "LIMIT_EXCEEDED", "severity": "high", "tool": "refund_order", "message": "m", "detail": [], "gates": True}
    decision = release(ONE, {"gw.json": unchecked_report("FAIL", [bad])})
    assert decision.verdict == BLOCKED and decision.exit_code == 1
