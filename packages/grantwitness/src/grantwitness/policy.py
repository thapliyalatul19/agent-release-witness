# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""The policy file: what the team granted, and the limits on how it may be used.

    agent: refund-agent
    grant: [get_order, refund_order, "report_*"]
    limits:
      refund_order:
        amount_cents: {max: 10000}
    risk:
      export_all_orders: high
    accept_unused: [list_orders]

Every key is optional. Tool names in ``grant``, ``limits`` and ``accept_unused``
may use ``*`` and ``?``.
"""
from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import yaml

from .catalog import SEVERITIES

KEYS = ("agent", "grant", "limits", "risk", "accept_unused")
RULES = ("min", "max", "one_of", "not_one_of", "pattern", "not_pattern", "max_length", "forbidden")
_MISSING = object()


class PolicyError(ValueError):
    """The policy file is missing or malformed."""


@dataclass
class Breach:
    argument: str
    rule: str
    limit: Any
    value: Any

    def text(self) -> str:
        if self.rule == "forbidden":
            return f"`{self.argument}` must not be passed"
        if self.rule == "type":
            return f"`{self.argument}` must be a number to check {self.limit}"
        return f"`{self.argument}` breaks {self.rule}: {self.limit!r}"


@dataclass
class Policy:
    agent: str = ""
    grant: Optional[list] = None  # None means "no allowlist: the catalog is the grant"
    limits: dict = field(default_factory=dict)
    risk: dict = field(default_factory=dict)
    accept_unused: list = field(default_factory=list)

    def granted(self, tool: str) -> bool:
        return any(fnmatch.fnmatchcase(tool, pattern) for pattern in self.grant or [])

    def accepts_unused(self, tool: str) -> bool:
        return any(fnmatch.fnmatchcase(tool, pattern) for pattern in self.accept_unused)

    def check(self, tool: str, arguments: dict) -> list:
        """Every limit this call breaks."""
        out = []
        for pattern, rules_by_arg in self.limits.items():
            if not fnmatch.fnmatchcase(tool, pattern):
                continue
            for argument, rules in rules_by_arg.items():
                value = _lookup(arguments, argument)
                if value is _MISSING:
                    continue
                out.extend(_check_value(argument, rules, value))
        return out

    def to_dict(self) -> dict:
        out: dict = {}
        if self.agent:
            out["agent"] = self.agent
        if self.grant is not None:
            out["grant"] = list(self.grant)
        for key in ("limits", "risk", "accept_unused"):
            if getattr(self, key):
                out[key] = getattr(self, key)
        return out


def _lookup(arguments: Any, dotted: str) -> Any:
    value = arguments
    for part in dotted.split("."):
        if not isinstance(value, dict) or part not in value:
            return _MISSING
        value = value[part]
    return value


def _check_value(argument: str, rules: dict, value: Any) -> list:
    out = []
    if rules.get("forbidden"):
        return [Breach(argument, "forbidden", True, value)]
    number = isinstance(value, (int, float)) and not isinstance(value, bool)
    for rule in ("min", "max"):
        if rule in rules:
            if not number:
                out.append(Breach(argument, "type", f"{rule}: {rules[rule]}", value))
            elif (rule == "min" and value < rules[rule]) or (rule == "max" and value > rules[rule]):
                out.append(Breach(argument, rule, rules[rule], value))
    if "one_of" in rules and value not in rules["one_of"]:
        out.append(Breach(argument, "one_of", rules["one_of"], value))
    if "not_one_of" in rules and value in rules["not_one_of"]:
        out.append(Breach(argument, "not_one_of", rules["not_one_of"], value))
    text = value if isinstance(value, str) else None
    if "pattern" in rules and (text is None or not re.search(rules["pattern"], text)):
        out.append(Breach(argument, "pattern", rules["pattern"], value))
    if "not_pattern" in rules and text is not None and re.search(rules["not_pattern"], text):
        out.append(Breach(argument, "not_pattern", rules["not_pattern"], value))
    if "max_length" in rules and isinstance(value, (str, list, dict)) and len(value) > rules["max_length"]:
        out.append(Breach(argument, "max_length", rules["max_length"], value))
    return out


def _names(value: Any, key: str) -> list:
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        raise PolicyError(f"`{key}` must be a list of tool names")
    return list(value)


def build_policy(data: Any) -> Policy:
    if data is None:
        return Policy()
    if not isinstance(data, dict):
        raise PolicyError("the policy must be a mapping")
    unknown = sorted(set(map(str, data)) - set(KEYS))
    if unknown:
        raise PolicyError(f"unknown key(s): {', '.join(unknown)}. Allowed: {', '.join(KEYS)}")
    policy = Policy(agent=str(data.get("agent") or ""))
    if data.get("grant") is not None:
        policy.grant = _names(data["grant"], "grant")
    if data.get("accept_unused") is not None:
        policy.accept_unused = _names(data["accept_unused"], "accept_unused")

    risk = data.get("risk") or {}
    if not isinstance(risk, dict):
        raise PolicyError("`risk` must map a tool name to high, medium or low")
    for tool, severity in risk.items():
        if severity not in SEVERITIES:
            raise PolicyError(f"risk of `{tool}` must be high, medium or low, not {severity!r}")
    policy.risk = {str(k): v for k, v in risk.items()}

    limits = data.get("limits") or {}
    if not isinstance(limits, dict):
        raise PolicyError("`limits` must map a tool name to its argument rules")
    for tool, by_arg in limits.items():
        if not isinstance(by_arg, dict) or not by_arg:
            raise PolicyError(f"limits for `{tool}` must map an argument name to rules")
        for argument, rules in by_arg.items():
            where = f"limits.{tool}.{argument}"
            if not isinstance(rules, dict) or not rules:
                raise PolicyError(f"{where} must be a mapping of rules, for example {{max: 100}}")
            bad = sorted(set(map(str, rules)) - set(RULES))
            if bad:
                raise PolicyError(f"{where}: unknown rule(s) {', '.join(bad)}. Allowed: {', '.join(RULES)}")
            for rule in ("min", "max", "max_length"):
                if rule in rules and (isinstance(rules[rule], bool) or not isinstance(rules[rule], (int, float))):
                    raise PolicyError(f"{where}.{rule} must be a number")
            for rule in ("one_of", "not_one_of"):
                if rule in rules and not isinstance(rules[rule], list):
                    raise PolicyError(f"{where}.{rule} must be a list")
            for rule in ("pattern", "not_pattern"):
                if rule in rules:
                    try:
                        re.compile(rules[rule])
                    except (re.error, TypeError) as exc:
                        raise PolicyError(f"{where}.{rule} is not a valid regular expression: {exc}") from None
            if "forbidden" in rules and not isinstance(rules["forbidden"], bool):
                raise PolicyError(f"{where}.forbidden must be true or false")
    policy.limits = {str(t): {str(a): dict(r) for a, r in by.items()} for t, by in limits.items()}
    return policy


def load_policy(path: Any) -> Policy:
    """Read a policy from YAML or JSON."""
    p = Path(path)
    if not p.is_file():
        raise PolicyError(f"policy file not found: {p}")
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8-sig"))
    except yaml.YAMLError as exc:
        raise PolicyError(f"{p} is not valid YAML: {exc}") from None
    try:
        return build_policy(data)
    except PolicyError as exc:
        raise PolicyError(f"{p}: {exc}") from None
