# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""The demo: five releases of one agent, judged from real result files.

Every file under ``samples/`` was written by the tool it is named after. The
demo copies them into five release folders and runs the gate on each.

The demo pins its clock to DEMO_NOW so that its output, including waiver
dates, is the same on every run.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

from ..gate import Decision, evaluate
from ..policy import load_policy
from ..report import to_html, to_json

HERE = Path(__file__).resolve().parent
SAMPLES = HERE / "samples"
DEMO_NOW = datetime(2026, 11, 18, 12, 0, tzinfo=timezone.utc)

POLICY_HEAD = """\
# GateWitness demo policy. Paths are relative to this file.
release: {release}
fail_on: high
checks:
  - id: outcome            # did the agent change what it said it changed?
    kind: statewitness
    files: evidence/statewitness-*.json
  - id: permissions        # does it hold only the tools it uses?
    kind: grantwitness
    files: evidence/grantwitness.json
  - id: mcp-upgrade        # do recorded calls still pass the new tool schemas?
    kind: callwitness
    files: evidence/callwitness.json
  - id: incident-replay    # did the retried write create one record?
    kind: incident-forensics
    files: evidence/incident-forensics.json
  - id: alert-silences     # did the on-call scenarios behave as expected?
    kind: aiops-pack
    files: evidence/aiops-summary.json
  - id: tests
    kind: junit
    files: evidence/tests.xml
  - id: cost               # optional: skipped until a cost result exists
    kind: witness-result
    files: evidence/cost.json
    required: false
"""

WAIVER = """\
waivers:
  - check: permissions
    code: UNUSED_GRANT
    subject: delete_customer
    reason: The grant is removed in 1.4.1, tracked as SHOP-212.
    owner: payments-lead
    expires: {expires}
"""

CLEAN: Dict[str, str] = {
    "statewitness-refund.json": "statewitness-honest.json",
    "grantwitness.json": "grantwitness-suggested-allowlist.json",
    "callwitness.json": "callwitness-fixed.json",
    "incident-forensics.json": "incident-forensics-fixed.json",
    "aiops-summary.json": "aiops-summary.json",
    "tests.xml": "aiops-junit.xml",
}


@dataclass(frozen=True)
class Release:
    name: str
    story: str
    expected: str
    changes: Dict[str, Optional[str]]
    waiver_expires: str = ""


RELEASES = (
    Release("1-clean", "Every check has evidence and nothing is wrong.", "PASS", {}),
    Release(
        "2-broken",
        "The agent claimed a refund that never happened, called a tool it was not granted, "
        "breaks two recorded calls after an MCP upgrade, and a retried write made two records.",
        "BLOCKED",
        {
            "statewitness-refund.json": "statewitness-error-ignored.json",
            "grantwitness.json": "grantwitness-team-allowlist.json",
            "callwitness.json": "callwitness-breaking.json",
            "incident-forensics.json": "incident-forensics-duplicate.json",
        },
    ),
    Release(
        "3-missing",
        "Nothing is failing, but the outcome check never ran and its file is absent.",
        "INCOMPLETE",
        {"statewitness-refund.json": None},
    ),
    Release(
        "4-waived",
        "The agent holds a destructive tool it never uses. An owner waived that until 2026-12-02.",
        "PASS",
        {"grantwitness.json": "grantwitness-no-allowlist.json"},
        waiver_expires="2026-12-02",
    ),
    Release(
        "5-waiver-expired",
        "The same release, but the waiver ran out on 2026-11-10.",
        "BLOCKED",
        {"grantwitness.json": "grantwitness-no-allowlist.json"},
        waiver_expires="2026-11-10",
    ),
)


def build_release(release: Release, target: Path) -> Path:
    """Write one release folder and return the path of its policy file."""
    evidence = target / "evidence"
    evidence.mkdir(parents=True, exist_ok=True)
    files = dict(CLEAN)
    files.update(release.changes)
    for name, sample in files.items():
        if sample is not None:
            (evidence / name).write_bytes((SAMPLES / sample).read_bytes())
    text = POLICY_HEAD.format(release=f"refund-agent 1.4.0 ({release.name})")
    if release.waiver_expires:
        text += WAIVER.format(expires=release.waiver_expires)
    policy = target / "gatewitness.yaml"
    policy.write_bytes(text.encode("utf-8"))
    return policy


def run_release(release: Release, target: Path) -> Decision:
    policy = build_release(release, target)
    decision = evaluate(load_policy(policy), now=DEMO_NOW)
    (target / "decision.json").write_bytes(to_json(decision).encode("utf-8"))
    (target / "decision.html").write_bytes(to_html(decision).encode("utf-8"))
    return decision


def run_all(out: Path) -> List[Decision]:
    return [run_release(release, out / release.name) for release in RELEASES]
