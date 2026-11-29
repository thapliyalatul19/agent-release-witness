# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""The tool catalog: what an MCP server offers, and how risky each tool says it is.

Risk comes from the MCP tool annotations (``readOnlyHint``, ``destructiveHint``).
The MCP specification calls these hints and says a client must not trust them
unless the server is trusted, so a policy file can override any of them.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

SEVERITIES = ("high", "medium", "low")

_SNAKE = {
    "read_only_hint": "readOnlyHint",
    "destructive_hint": "destructiveHint",
    "idempotent_hint": "idempotentHint",
    "open_world_hint": "openWorldHint",
}
_HINTS = tuple(_SNAKE.values())


class CatalogError(ValueError):
    """The catalog file is missing or is not a tool list."""


@dataclass
class Tool:
    name: str
    title: str = ""
    description: str = ""
    annotations: dict = field(default_factory=dict)
    risk: str = "unannotated"  # read-only | write | destructive | unannotated
    severity: str = "medium"  # how bad an unused grant of this tool is
    risk_note: str = ""

    def label(self) -> str:
        return f"{self.risk} ({self.risk_note})" if self.risk_note else self.risk

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "title": self.title,
            "risk": self.risk,
            "severity": self.severity,
            "risk_note": self.risk_note,
            "annotations": self.annotations,
        }


def normalize_annotations(raw: Any) -> dict:
    """Keep the four behaviour hints, under their wire names."""
    if not isinstance(raw, dict):
        return {}
    out = {}
    for key, value in raw.items():
        key = _SNAKE.get(key, key)
        if key in _HINTS and isinstance(value, bool):
            out[key] = value
    return out


def classify(annotations: dict) -> tuple:
    """Return (risk, severity, note) for a set of annotations."""
    if not annotations or not any(h in annotations for h in ("readOnlyHint", "destructiveHint")):
        return ("unannotated", "medium", "")
    if annotations.get("readOnlyHint") is True:
        return ("read-only", "low", "")
    if annotations.get("destructiveHint") is False:
        return ("write", "medium", "")
    if "destructiveHint" in annotations:
        return ("destructive", "high", "")
    return ("destructive", "high", "MCP default when destructiveHint is absent")


def make_tool(raw: dict) -> Tool:
    annotations = normalize_annotations(raw.get("annotations"))
    risk, severity, note = classify(annotations)
    title = raw.get("title") or (raw.get("annotations") or {}).get("title") or ""
    return Tool(
        name=raw["name"],
        title=str(title),
        description=str(raw.get("description") or ""),
        annotations=annotations,
        risk=risk,
        severity=severity,
        risk_note=note,
    )


def unknown_tool(name: str) -> Tool:
    """A tool that was called or granted but is in no catalog."""
    return Tool(name=name)


def tools_from_json(data: Any) -> list:
    """Accept ``{"tools": [...]}``, a JSON-RPC result envelope, or a bare list."""
    if isinstance(data, dict) and isinstance(data.get("result"), dict):
        data = data["result"]
    if isinstance(data, dict):
        data = data.get("tools")
    if not isinstance(data, list):
        raise CatalogError("expected a tool list: {\"tools\": [...]} or a tools/list result")
    seen, out = set(), []
    for item in data:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str) or not item["name"].strip():
            raise CatalogError("every tool needs a non-empty \"name\"")
        if item["name"] in seen:
            raise CatalogError(f"duplicate tool name: {item['name']}")
        seen.add(item["name"])
        out.append(item)
    return out


def load_catalog(path: Any) -> list:
    """Read a saved catalog file and return the raw tool dicts."""
    p = Path(path)
    if not p.is_file():
        raise CatalogError(f"catalog file not found: {p}")
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
    except ValueError as exc:
        raise CatalogError(f"{p} is not valid JSON: {exc}") from None
    try:
        return tools_from_json(data)
    except CatalogError as exc:
        raise CatalogError(f"{p}: {exc}") from None


def slim(raw: dict) -> dict:
    """The compact view of a tool that the audit needs. Input schemas are left out.

    This is a view only. A log recorded by ``arw record`` keeps the whole tool
    object, and ``LogData.catalog_full`` returns it with its input schema.
    """
    out = {"name": raw.get("name")}
    for key in ("title", "description"):
        if isinstance(raw.get(key), str) and raw[key]:
            out[key] = raw[key][:300]
    if isinstance(raw.get("annotations"), dict):
        out["annotations"] = raw["annotations"]
    return out


def apply_overrides(tools: dict, overrides: Optional[dict]) -> None:
    """Let the policy file set the severity of a tool. The server's hint is kept in the label."""
    for name, severity in (overrides or {}).items():
        tool = tools.get(name)
        if tool is None:
            continue
        if tool.severity != severity:
            tool.risk_note = f"marked {severity} by the policy file"
        tool.severity = severity
