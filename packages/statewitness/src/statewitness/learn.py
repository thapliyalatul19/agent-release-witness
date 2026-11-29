# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Turn the changes seen in one good run into a starting ``expect`` block."""
from __future__ import annotations

import re
from typing import Any, Optional

from .diff import diff
from .paths import covers, render
from .probes import Snapshot

# Values that differ on every run: timestamps and random ids. A check that
# pins one of these would fail the second time it is used.
_VOLATILE = re.compile(
    r"^(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2})?(\.\d+)?(Z|[+-]\d{2}:?\d{2})?"
    r"|[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})$"
)


def is_volatile(value: Any) -> bool:
    return isinstance(value, str) and _VOLATILE.match(value) is not None


def _stable(value: Any, drop: list, left_out: set) -> Any:
    """A row without its key columns and without values that change every run."""
    if not isinstance(value, dict):
        return value
    out = {}
    for k, v in value.items():
        if k in drop:
            continue
        if is_volatile(v):
            left_out.add(k)
            continue
        out[k] = v
    return out


def suggest(spec: Any, before: Snapshot, after: Snapshot, left_out: Optional[set] = None) -> list:
    """One expectation per observed change that the spec does not already allow.

    New and removed entries are written with a ``*`` in place of their key,
    because generated ids differ from run to run. For SQLite rows the primary
    key columns are left out of ``where`` for the same reason, and so are
    timestamps and UUIDs. The names of fields left out that way are added to
    ``left_out`` when the caller passes a set.
    """
    left_out = set() if left_out is None else left_out
    items: list = []
    merged: dict = {}
    for change in diff(before.state, after.state):
        if any(covers(p, change.path) for p in spec.allow):
            continue
        if change.kind == "changed":
            item: dict = {"changed": render(change.path)}
            if is_volatile(change.after):
                left_out.add(change.path[-1])
            else:
                item.update({"from": change.before, "to": change.after})
            items.append(item)
            continue
        value = change.after if change.kind == "added" else change.before
        if len(change.path) == 1:
            items.append({change.kind: render(change.path)})
            continue
        resource = change.path[0]
        pk = (after.meta.get(resource) or before.meta.get(resource) or {}).get("pk") or {}
        drop = pk.get(change.path[1], []) if len(change.path) == 3 else []
        item = {change.kind: render(change.path[:-1] + ("*",))}
        where = _stable(value, drop, left_out)
        if isinstance(where, dict) and where:
            item["where"] = where
        key = repr(sorted(item.items(), key=lambda kv: kv[0]))
        if key in merged:
            merged[key]["count"] = merged[key].get("count", 1) + 1
        else:
            merged[key] = item
            items.append(item)
    return items


def to_yaml(items: list) -> str:
    import yaml

    if not items:
        return "# Nothing in the watched state changed during this run.\nexpect: []\n"
    return yaml.safe_dump({"expect": items}, sort_keys=False, allow_unicode=True, default_flow_style=False)
