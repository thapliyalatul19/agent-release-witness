# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Every tool prints the one package version and its own name."""
import pytest

from agent_release_witness import __version__
from agent_release_witness.cli import TOOLS, main
from agent_release_witness.report import WARN, _tag

NAMES = {
    "state": "statewitness",
    "mcp": "callwitness",
    "grant": "grantwitness",
    "cost": "agentcostwitness",
    "gate": "gatewitness",
    "forensics": "incident-forensics",
    "aiops": "alertpack",
}


def test_every_tool_is_covered():
    assert set(NAMES) == set(TOOLS)


@pytest.mark.parametrize("tool, name", sorted(NAMES.items()))
def test_version_is_the_package_version_with_the_tool_name(tool, name, capsys):
    assert main([tool, "--version"]) == 0
    assert capsys.readouterr().out.strip() == f"{name} {__version__}"


def test_a_state_result_with_no_claim_is_not_shown_as_a_pass():
    assert "NO_CLAIM" in WARN and 'class="tag warn"' in _tag("NO_CLAIM")
