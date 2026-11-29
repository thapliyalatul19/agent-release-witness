# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""A tool's own severity words and its ``blocking`` flag, read through the shared format."""
import pytest

from gatewitness.readers import _read_witness, _witness_severity


@pytest.mark.parametrize(
    "severity, blocking, expected",
    [
        ("error", None, "high"),
        ("warning", None, "medium"),
        ("info", None, "info"),
        ("medium", None, "medium"),
        ("something-new", None, "high"),   # unknown word, no flag: never guess lower
        (None, None, "high"),
        ("warning", True, "high"),         # the tool says it blocks
        ("info", True, "high"),
        ("error", False, "medium"),        # the tool says it does not block
        ("something-new", False, "medium"),
        ("warning", False, "medium"),
        ("info", False, "info"),
    ],
)
def test_severity_mapping(severity, blocking, expected):
    assert _witness_severity(severity, blocking) == expected


def test_non_blocking_data_gap_does_not_block():
    """Seen with the cost tool: a data-gap warning marked ``blocking: false`` was counted as a blocker."""
    data = {
        "schema_version": "1.0", "tool": "agentcostwitness", "verdict": "OVER_BUDGET",
        "findings": [
            {"code": "DATA_INCOMPLETE", "severity": "warning", "blocking": False, "message": "no price file"},
            {"code": "BUDGET_EXCEEDED", "severity": "error", "blocking": True, "message": "input tokens over budget"},
        ],
    }
    found = {f.code: f.severity for f in _read_witness(data).findings}
    assert found == {"DATA_INCOMPLETE": "medium", "BUDGET_EXCEEDED": "high"}
