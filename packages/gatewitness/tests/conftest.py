# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from gatewitness.demo import SAMPLES
from gatewitness.gate import evaluate
from gatewitness.policy import load_policy

NOW = datetime(2026, 11, 18, 12, 0, tzinfo=timezone.utc)


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))
    return path


def sample(name: str) -> Path:
    return SAMPLES / name


@pytest.fixture
def release(tmp_path):
    """Build a release folder and judge it.

    ``files`` maps a name under evidence/ to a sample file name, or to raw
    text when the value starts with ``{``, ``<`` or is empty.
    """

    def build(policy: str, files: dict, now: datetime = NOW):
        for name, source in files.items():
            target = tmp_path / "evidence" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            if source == "" or source[:1] in "{<[" or source.startswith("not "):
                target.write_bytes(source.encode("utf-8"))
            else:
                target.write_bytes(sample(source).read_bytes())
        path = write(tmp_path / "gatewitness.yaml", policy)
        return evaluate(load_policy(path), now=now)

    build.root = tmp_path
    return build
