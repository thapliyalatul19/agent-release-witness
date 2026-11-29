# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""The GitHub Action files parse and keep the contract the docs describe."""
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parent.parent
WORKFLOWS = REPO / ".github" / "workflows"


def load(path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def action():
    return load(REPO / "action.yml")


def test_inputs_and_output(action):
    assert set(action["inputs"]) == {"policy", "root", "wheel", "today", "report-dir"}
    assert action["inputs"]["policy"]["required"] is True
    assert action["inputs"]["report-dir"]["default"] == "release-gate-report"
    assert "decision" in action["outputs"]


def test_composite_steps_install_then_gate(action):
    assert action["runs"]["using"] == "composite"
    steps = action["runs"]["steps"]
    assert [s.get("id") for s in steps] == [None, "gate"]
    assert all(s["shell"] == "bash" for s in steps)
    gate = steps[1]["run"]
    for flag in ("gate check", "--no-color", "--json", "--md", "--html", "--junit"):
        assert flag in gate
    assert 'exit "$rc"' in gate  # the gate's exit code is the step result


def test_no_artifact_upload_or_setup_python(action):
    text = (REPO / "action.yml").read_text(encoding="utf-8")
    assert "upload-artifact" not in text and "setup-python" not in text


@pytest.mark.parametrize("name", ["release-gate.yml", "action-selftest.yml"])
def test_workflows_use_the_local_action(name):
    wf = load(WORKFLOWS / name)
    triggers = wf.get("on", wf.get(True))  # PyYAML reads a bare "on" as True
    assert "pull_request" in triggers
    uses = [s.get("uses") for job in wf["jobs"].values() for s in job["steps"]]
    assert "./" in uses


def test_selftest_has_pass_and_blocked_jobs():
    wf = load(WORKFLOWS / "action-selftest.yml")
    assert set(wf["jobs"]) == {"pass-case", "blocked-case"}
    blocked = [s for s in wf["jobs"]["blocked-case"]["steps"] if s.get("uses") == "./"][0]
    assert blocked["continue-on-error"] is True
    assert "action-fixtures/blocked" in blocked["with"]["policy"]


@pytest.mark.parametrize("case", ["pass", "blocked"])
def test_fixture_policy_and_evidence_exist(case):
    folder = REPO / "action-fixtures" / case
    policy = load(folder / "gatewitness.yaml")
    for check in policy["checks"]:
        if check.get("required", True):
            assert list(folder.glob(check["files"])), check["id"]
