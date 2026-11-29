# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""GateWitness: one release decision from the evidence files your agent checks already write."""

from agent_release_witness import __version__  # one version for the whole package

from .gate import Decision, evaluate  # noqa: E402
from .model import Evidence, EvidenceError, Finding  # noqa: E402
from .policy import Policy, PolicyError, load_policy  # noqa: E402
from .readers import identify, load_evidence  # noqa: E402

__all__ = [
    "Decision",
    "Evidence",
    "EvidenceError",
    "Finding",
    "Policy",
    "PolicyError",
    "evaluate",
    "identify",
    "load_evidence",
    "load_policy",
    "__version__",
]
