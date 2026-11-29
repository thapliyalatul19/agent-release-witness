# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Load and validate a StateWitness spec."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path as FsPath
from typing import Any, Optional

from . import paths
from .probes import PROBE_KINDS

TOP_KEYS = {
    "version", "name", "description", "state", "claim", "expect",
    "allow", "ignore", "redact", "frame", "settle", "evidence",
}
EXPECT_KINDS = ("changed", "added", "removed", "unchanged", "value", "call")
WORK_KINDS = ("changed", "added", "removed", "value", "call")
EXPECT_KEYS = {
    "changed": {"from", "to", "count", "via", "name"},
    "added": {"where", "count", "via", "name"},
    "removed": {"where", "count", "via", "name"},
    "unchanged": {"name"},
    "value": {"equals", "via", "name"},
    "call": {"args", "ok", "count", "name"},
}
PROBE_KEYS = {
    "sqlite": {"tables", "exclude", "query", "key", "scalar", "timeout"},
    "file": {"as"},
    "dir": {"as", "glob"},
    "http": {"as", "headers", "timeout"},
    "command": {"as", "timeout", "allow_fail"},
}
CLAIM_KEYS = {"exit_code", "stdout_regex", "file", "field", "equals", "failure_regex", "failure_equals"}
UNSET = object()


class SpecError(Exception):
    """The spec is not valid. The message lists every problem found."""


@dataclass
class Expectation:
    index: int
    kind: str
    target: str
    name: str
    pattern: Optional[tuple] = None
    params: dict = field(default_factory=dict)
    via: Optional[dict] = None
    count: tuple = (1, None)  # (min, max); max None means no upper bound

    @property
    def is_work(self) -> bool:
        return self.kind in WORK_KINDS


@dataclass
class Spec:
    name: str
    root: FsPath
    resources: dict
    expect: list
    claim: dict = field(default_factory=lambda: {"exit_code": 0})
    allow: list = field(default_factory=list)
    ignore: list = field(default_factory=list)
    redact: list = field(default_factory=list)
    frame: str = "strict"
    settle: dict = field(default_factory=lambda: {"wait": 0.0, "timeout": 0.0, "interval": 0.25})
    call_log: Optional[str] = None
    description: str = ""
    source: Optional[FsPath] = None


def _count(raw: Any, default: tuple, where: str, errors: list) -> tuple:
    if raw is UNSET:
        return default
    if isinstance(raw, bool):
        errors.append(f"{where}: count must be a number or {{min, max}}")
        return default
    if isinstance(raw, int):
        return (raw, raw)
    if isinstance(raw, dict) and set(raw) <= {"min", "max"}:
        lo, hi = raw.get("min", 0), raw.get("max")
        if isinstance(lo, int) and (hi is None or isinstance(hi, int)):
            return (lo, hi)
    errors.append(f"{where}: count must be a number or {{min, max}}")
    return default


def _patterns(raw: Any, key: str, errors: list) -> list:
    if raw is None:
        return []
    if isinstance(raw, str):
        raw = [raw]
    out = []
    if not isinstance(raw, list):
        errors.append(f"{key}: must be a list of paths")
        return out
    for item in raw:
        try:
            out.append(paths.parse(item))
        except ValueError as exc:
            errors.append(f"{key}: {exc}")
    return out


def _via(raw: Any, where: str, errors: list) -> Optional[dict]:
    if raw is None:
        return None
    if isinstance(raw, str):
        return {"tool": raw, "args": None}
    if isinstance(raw, dict) and isinstance(raw.get("tool"), str) and set(raw) <= {"tool", "args"}:
        return {"tool": raw["tool"], "args": raw.get("args")}
    errors.append(f"{where}: via must be a tool name or {{tool, args}}")
    return None


def _expectation(index: int, raw: Any, errors: list) -> Optional[Expectation]:
    where = f"expect[{index}]"
    if not isinstance(raw, dict):
        errors.append(f"{where}: must be a mapping")
        return None
    kinds = [k for k in EXPECT_KINDS if k in raw]
    if len(kinds) != 1:
        errors.append(f"{where}: needs exactly one of {', '.join(EXPECT_KINDS)}")
        return None
    kind = kinds[0]
    target = raw[kind]
    if not isinstance(target, str) or not target.strip():
        errors.append(f"{where}: {kind} must be a path" if kind != "call" else f"{where}: call must be a tool name")
        return None
    unknown = set(raw) - {kind} - EXPECT_KEYS[kind]
    if unknown:
        errors.append(
            f"{where}: unknown key(s) {', '.join(sorted(unknown))} for {kind} "
            f"(allowed: {', '.join(sorted(EXPECT_KEYS[kind]))})"
        )
    pattern = None
    if kind != "call":
        try:
            pattern = paths.parse(target)
        except ValueError as exc:
            errors.append(f"{where}: {exc}")
    params = {k: raw[k] for k in ("from", "to", "where", "equals", "args", "ok") if k in raw}
    for key, value in params.items():
        paths.check_matcher(value, f"{where}.{key}", errors)
    if kind == "value" and "equals" not in raw:
        errors.append(f"{where}: value needs equals")
    if "ok" in params and not isinstance(params["ok"], bool):
        errors.append(f"{where}: ok must be true or false")
    default = (1, 1) if kind in ("added", "removed") else (1, None)
    return Expectation(
        index=index,
        kind=kind,
        target=target.strip(),
        name=str(raw.get("name") or f"{kind} {target.strip()}"),
        pattern=pattern,
        params=params,
        via=_via(raw.get("via"), where, errors),
        count=_count(raw.get("count", UNSET), default, where, errors),
    )


def build_spec(data: Any, root: Optional[FsPath] = None, source: Optional[FsPath] = None) -> Spec:
    """Turn parsed YAML or JSON into a Spec. Raises SpecError listing all problems."""
    errors: list = []
    if not isinstance(data, dict):
        raise SpecError("spec must be a mapping at the top level")
    unknown = set(data) - TOP_KEYS
    if unknown:
        errors.append(f"unknown top-level key(s): {', '.join(sorted(map(str, unknown)))}")
    if data.get("version", 1) != 1:
        errors.append(f"version {data.get('version')!r} is not supported (this build reads version 1)")

    resources = data.get("state")
    if not isinstance(resources, dict) or not resources:
        errors.append("state: list at least one resource to watch")
        resources = {}
    for name, cfg in resources.items():
        where = f"state.{name}"
        if "/" in str(name):
            errors.append(f"{where}: resource names cannot contain '/'")
        if not isinstance(cfg, dict):
            errors.append(f"{where}: must be a mapping")
            continue
        kinds = [k for k in PROBE_KINDS if k in cfg]
        if len(kinds) != 1:
            errors.append(f"{where}: needs exactly one of {', '.join(PROBE_KINDS)}")
            continue
        extra = set(cfg) - {kinds[0]} - PROBE_KEYS[kinds[0]]
        if extra:
            errors.append(f"{where}: unknown key(s) {', '.join(sorted(extra))} for a {kinds[0]} resource")
        if "as" in cfg and cfg["as"] not in ("hash", "text", "json", "lines"):
            errors.append(f"{where}: as must be hash, text, json or lines")
    resources = {str(k): v for k, v in resources.items()}

    expect = []
    raw_expect = data.get("expect") or []
    if not isinstance(raw_expect, list):
        errors.append("expect: must be a list")
        raw_expect = []
    for i, raw in enumerate(raw_expect):
        exp = _expectation(i, raw, errors)
        if exp is None:
            continue
        if exp.pattern and exp.pattern[0] not in resources and not (set("*?[") & set(exp.pattern[0])):
            errors.append(
                f"expect[{i}]: path starts with {exp.pattern[0]!r}, which is not a resource "
                f"under state (have: {', '.join(resources) or 'none'})"
            )
        expect.append(exp)

    claim = data.get("claim", {"exit_code": 0})
    if not isinstance(claim, dict) or set(claim) - CLAIM_KEYS:
        errors.append(f"claim: allowed keys are {', '.join(sorted(CLAIM_KEYS))}")
        claim = {"exit_code": 0}
    if ("field" in claim or "equals" in claim) and "file" not in claim:
        errors.append("claim: field and equals need file")
    if "failure_equals" in claim and "file" not in claim:
        errors.append("claim: failure_equals needs file")
    if "failure_regex" in claim:
        try:
            if not isinstance(claim["failure_regex"], str):
                raise TypeError
            re.compile(claim["failure_regex"])
        except (TypeError, re.error):
            errors.append("claim: failure_regex must be a valid regular expression")
    if "failure_equals" in claim:
        paths.check_matcher(claim["failure_equals"], "claim.failure_equals", errors)

    frame = data.get("frame", "strict")
    if frame not in ("strict", "open"):
        errors.append("frame: must be strict or open")

    settle = {"wait": 0.0, "timeout": 0.0, "interval": 0.25}
    raw_settle = data.get("settle") or {}
    if not isinstance(raw_settle, dict) or set(raw_settle) - set(settle):
        errors.append("settle: allowed keys are wait, timeout, interval (seconds)")
    else:
        for key, value in raw_settle.items():
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
                errors.append(f"settle.{key}: must be a number of seconds")
            else:
                settle[key] = float(value)

    evidence = data.get("evidence") or {}
    if not isinstance(evidence, dict) or set(evidence) - {"mcp_calls"}:
        errors.append("evidence: the only key is mcp_calls (path to the tap's call log)")
        evidence = {}

    spec = Spec(
        name=str(data.get("name") or (source.stem if source else "statewitness")),
        root=(root or (source.parent if source else FsPath.cwd())).resolve(),
        resources=resources,
        expect=expect,
        claim=claim,
        allow=_patterns(data.get("allow"), "allow", errors),
        ignore=_patterns(data.get("ignore"), "ignore", errors),
        redact=_patterns(data.get("redact"), "redact", errors),
        frame=frame,
        settle=settle,
        call_log=evidence.get("mcp_calls"),
        description=str(data.get("description") or ""),
        source=source,
    )
    if errors:
        label = str(source) if source else "spec"
        raise SpecError(f"{label} has {len(errors)} problem(s):\n  - " + "\n  - ".join(errors))
    return spec


def load_spec(path: Any, root: Any = None) -> Spec:
    """Read a ``.yaml``, ``.yml`` or ``.json`` spec file."""
    source = FsPath(path)
    try:
        text = source.read_text(encoding="utf-8")
    except OSError as exc:
        raise SpecError(f"cannot read spec {source}: {exc}") from exc
    try:
        if source.suffix.lower() == ".json":
            data = json.loads(text)
        else:
            import yaml

            data = yaml.safe_load(text)
    except Exception as exc:  # yaml.YAMLError or ValueError
        raise SpecError(f"cannot parse spec {source}: {exc}") from exc
    return build_spec(data, root=FsPath(root) if root else None, source=source.resolve())
