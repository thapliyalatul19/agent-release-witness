# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""The shapes every reader produces and the gate consumes."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import List, Optional

SEVERITIES = ("info", "low", "medium", "high")
RANK = {name: i for i, name in enumerate(SEVERITIES)}

OK = "ok"
INCONCLUSIVE = "inconclusive"


class EvidenceError(Exception):
    """An evidence file could not be read or is not what it claims to be."""


@dataclass
class Finding:
    """One thing an evidence file reports.

    ``tool_blocked`` is true when the tool that wrote the file already marked
    this finding as failing its own gate (for example GrantWitness ``--strict``).
    """

    code: str
    severity: str
    message: str
    subject: str = ""
    tool_blocked: bool = False

    def to_dict(self) -> dict:
        return {
            "code": self.code,
            "severity": self.severity,
            "subject": self.subject,
            "message": self.message,
        }


@dataclass
class Evidence:
    """One evidence file, reduced to what a release decision needs."""

    kind: str
    path: str
    status: str  # OK or INCONCLUSIVE
    verdict: str  # the tool's own word, unchanged
    summary: str
    findings: List[Finding] = field(default_factory=list)
    subject: str = ""
    tool_version: str = ""
    generated_at: Optional[datetime] = None
    sha256: str = ""
