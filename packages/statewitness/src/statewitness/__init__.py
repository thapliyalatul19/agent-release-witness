# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""StateWitness: check what an agent actually changed against what it said it did."""

from agent_release_witness import __version__  # one version for the whole package

from .api import Watch, watch  # noqa: E402
from .probes import ProbeError, Snapshot, take_snapshot  # noqa: E402
from .spec import Spec, SpecError, build_spec, load_spec  # noqa: E402
from .verdict import Result, Verdict, evaluate  # noqa: E402

__all__ = [
    "ProbeError",
    "Result",
    "Snapshot",
    "Spec",
    "SpecError",
    "Verdict",
    "Watch",
    "build_spec",
    "evaluate",
    "load_spec",
    "take_snapshot",
    "watch",
    "__version__",
]
