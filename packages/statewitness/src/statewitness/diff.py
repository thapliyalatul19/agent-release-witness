# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Deep diff of two state trees."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .paths import MISSING, Path


@dataclass(frozen=True)
class Change:
    """One difference between the before and after state.

    ``added`` and ``removed`` are reported once at the top of the new or lost
    subtree, so a new database row is one change, not one per column.
    """

    path: Path
    kind: str  # "added" | "removed" | "changed"
    before: Any
    after: Any


def same(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    return a == b


def diff(before: Any, after: Any, path: Path = ()) -> list:
    """List the changes that turn ``before`` into ``after``."""
    if isinstance(before, dict) and isinstance(after, dict):
        out: list = []
        for key in list(before) + [k for k in after if k not in before]:
            sub = path + (key,)
            if key not in after:
                out.append(Change(sub, "removed", before[key], MISSING))
            elif key not in before:
                out.append(Change(sub, "added", MISSING, after[key]))
            else:
                out.extend(diff(before[key], after[key], sub))
        return out
    if isinstance(before, list) and isinstance(after, list):
        out = []
        for i in range(max(len(before), len(after))):
            sub = path + (str(i),)
            if i >= len(after):
                out.append(Change(sub, "removed", before[i], MISSING))
            elif i >= len(before):
                out.append(Change(sub, "added", MISSING, after[i]))
            else:
                out.extend(diff(before[i], after[i], sub))
        return out
    if same(before, after):
        return []
    return [Change(path, "changed", before, after)]
