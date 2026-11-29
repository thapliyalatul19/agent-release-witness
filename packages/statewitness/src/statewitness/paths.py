# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Paths into a state tree, glob patterns over them, and value matchers.

A state tree is plain JSON-like data: dicts, lists and scalars. A path is a
tuple of string segments. In specs a path is written with slashes, for example
``db/orders/1001/status``. ``*`` matches one segment and ``**`` matches any
number of segments, including none.
"""
from __future__ import annotations

import fnmatch
import json
import re
from typing import Any, Iterable

Path = tuple  # tuple[str, ...]


class _Missing:
    """Marks a path that does not exist. Different from a JSON null."""

    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "MISSING"

    def __bool__(self) -> bool:
        return False


MISSING = _Missing()

_GLOB_CHARS = set("*?[")


def escape_key(key: Any) -> str:
    """Turn a dict key into one path segment. Slashes inside a key are escaped."""
    return str(key).replace("%", "%25").replace("/", "%2F")


def parse(pattern: str) -> Path:
    """Parse ``a/b/*`` into ``('a', 'b', '*')``. Raises ValueError when empty."""
    if not isinstance(pattern, str) or not pattern.strip().strip("/"):
        raise ValueError("path is empty")
    parts = pattern.strip().strip("/").split("/")
    if any(p == "" for p in parts):
        raise ValueError(f"path {pattern!r} has an empty segment")
    return tuple(parts)


def render(path: Iterable[str]) -> str:
    return "/".join(path)


def _seg_match(pattern_seg: str, seg: str) -> bool:
    if not (_GLOB_CHARS & set(pattern_seg)):
        return pattern_seg == seg
    return fnmatch.fnmatchcase(seg, pattern_seg)


def matches(pattern: Path, path: Path) -> bool:
    """True when the whole path matches the whole pattern."""

    def go(pi: int, si: int) -> bool:
        if pi == len(pattern):
            return si == len(path)
        if pattern[pi] == "**":
            return any(go(pi + 1, k) for k in range(si, len(path) + 1))
        if si == len(path):
            return False
        return _seg_match(pattern[pi], path[si]) and go(pi + 1, si + 1)

    return go(0, 0)


def covers(pattern: Path, path: Path) -> bool:
    """True when the path is at or below a node the pattern names."""
    return any(matches(pattern, path[:k]) for k in range(1, len(path) + 1))


def reaches_below(pattern: Path, path: Path) -> bool:
    """True when the pattern can match something strictly below the path."""
    for i, seg in enumerate(path):
        if i >= len(pattern):
            return False
        if pattern[i] == "**":
            return True
        if not _seg_match(pattern[i], seg):
            return False
    return len(pattern) > len(path)


def children(node: Any):
    if isinstance(node, dict):
        return node.items()
    if isinstance(node, list):
        return ((str(i), v) for i, v in enumerate(node))
    return ()


def lookup(tree: Any, path: Path) -> Any:
    """Value at a concrete path, or MISSING."""
    node = tree
    for seg in path:
        if isinstance(node, dict):
            if seg not in node:
                return MISSING
            node = node[seg]
        elif isinstance(node, list):
            if not seg.isdigit() or int(seg) >= len(node):
                return MISSING
            node = node[int(seg)]
        else:
            return MISSING
    return node


def resolve(pattern: Path, tree: Any) -> list:
    """Every concrete path in the tree that matches the pattern, in tree order."""
    out: list = []
    seen: set = set()

    def walk(node: Any, pi: int, path: Path) -> None:
        if pi == len(pattern):
            if path and path not in seen:
                seen.add(path)
                out.append(path)
            return
        seg = pattern[pi]
        if seg == "**":
            walk(node, pi + 1, path)
            for key, child in children(node):
                walk(child, pi, path + (key,))
            return
        if not (_GLOB_CHARS & set(seg)):
            child = lookup(node, (seg,))
            if child is not MISSING:
                walk(child, pi + 1, path + (seg,))
            return
        for key, child in children(node):
            if fnmatch.fnmatchcase(key, seg):
                walk(child, pi + 1, path + (key,))

    walk(tree, 0, ())
    return out


def prune(tree: Any, patterns: list, path: Path = ()) -> Any:
    """Copy of the tree without the nodes that match any pattern."""
    if not patterns:
        return tree
    if isinstance(tree, dict):
        return {
            k: prune(v, patterns, path + (k,))
            for k, v in tree.items()
            if not any(matches(p, path + (k,)) for p in patterns)
        }
    if isinstance(tree, list):
        return [prune(v, patterns, path + (str(i),)) for i, v in enumerate(tree)]
    return tree


# --- value matchers ---------------------------------------------------------


def is_matcher(value: Any) -> bool:
    """A dict whose keys all start with ``$`` is a matcher, not data."""
    return (
        isinstance(value, dict)
        and bool(value)
        and all(isinstance(k, str) and k.startswith("$") for k in value)
    )


def _compare(op: str, actual: Any, operand: Any) -> bool:
    try:
        if op == "$gt":
            return actual > operand
        if op == "$gte":
            return actual >= operand
        if op == "$lt":
            return actual < operand
        return actual <= operand
    except TypeError:
        return False


def _apply(op: str, operand: Any, actual: Any) -> bool:
    if op == "$any":
        return actual is not MISSING if operand else actual is MISSING
    if actual is MISSING:
        return False
    if op == "$regex":
        return isinstance(actual, str) and re.search(str(operand), actual) is not None
    if op in ("$gt", "$gte", "$lt", "$lte"):
        return _compare(op, actual, operand)
    if op == "$in":
        return any(value_matches(item, actual) for item in operand)
    if op == "$contains":
        if isinstance(actual, str):
            return str(operand) in actual
        if isinstance(actual, list):
            return any(value_matches(operand, item) for item in actual)
        if isinstance(actual, dict):
            return operand in actual
        return False
    if op == "$not":
        return not value_matches(operand, actual)
    raise ValueError(f"unknown matcher {op!r}")


KNOWN_OPS = ("$any", "$regex", "$gt", "$gte", "$lt", "$lte", "$in", "$contains", "$not")


def value_matches(expected: Any, actual: Any) -> bool:
    """Compare an expected value from a spec with an actual value from state.

    A matcher dict applies its operators. A plain dict matches as a subset, so
    ``{order_id: 1001}`` matches a row that has more columns. Everything else
    is compared for equality.
    """
    if is_matcher(expected):
        return all(_apply(op, operand, actual) for op, operand in expected.items())
    if actual is MISSING:
        return False
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            return False
        return all(
            value_matches(v, actual.get(escape_key(k), actual.get(k, MISSING)))
            for k, v in expected.items()
        )
    if isinstance(expected, list):
        return (
            isinstance(actual, list)
            and len(expected) == len(actual)
            and all(value_matches(e, a) for e, a in zip(expected, actual))
        )
    # True == 1 on purpose: SQLite stores booleans as integers.
    return expected == actual


def check_matcher(value: Any, where: str, errors: list) -> None:
    """Report unknown ``$`` operators anywhere inside a spec value."""
    if isinstance(value, dict):
        for k, v in value.items():
            if isinstance(k, str) and k.startswith("$") and k not in KNOWN_OPS:
                errors.append(f"{where}: unknown matcher {k!r} (known: {', '.join(KNOWN_OPS)})")
            check_matcher(v, where, errors)
    elif isinstance(value, list):
        for item in value:
            check_matcher(item, where, errors)


def fmt(value: Any, limit: int = 90) -> str:
    """Short, readable form of a value for messages."""
    if value is MISSING:
        return "(absent)"
    try:
        text = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    except (TypeError, ValueError):
        text = repr(value)
    if len(text) > limit:
        text = text[: limit - 3] + "..."
    return text
