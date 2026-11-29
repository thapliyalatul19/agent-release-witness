# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Strict, user-owned YAML configuration; no provider price lookups."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import yaml

from .model import ALL_METRICS, InputError

MAX_CONFIG_BYTES = 256 * 1024
RATE_KEYS = {"input_per_million", "output_per_million", "cache_read_per_million", "cache_write_per_million"}


class _StrictLoader(yaml.SafeLoader):
    def construct_mapping(self, node: Any, deep: bool = False) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str) or key in result:
                raise InputError("YAML mapping keys must be unique strings.")
            result[key] = self.construct_object(value_node, deep=deep)
        return result


def _decimal(loader: _StrictLoader, node: Any) -> Decimal:
    try:
        return Decimal(loader.construct_scalar(node).replace("_", ""))
    except InvalidOperation:
        raise InputError("YAML contains an invalid decimal value.") from None


_StrictLoader.add_constructor("tag:yaml.org,2002:float", _decimal)


def _mapping(value: Any, what: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise InputError(f"{what} must be a mapping.")
    return value


def _keys(value: dict[str, Any], allowed: set[str], what: str) -> None:
    if set(value) - allowed:
        raise InputError(f"{what} contains an unsupported field.")


def _read(path: Path) -> tuple[dict[str, Any], str]:
    try:
        with path.open("rb") as stream:
            raw = stream.read(MAX_CONFIG_BYTES + 1)
    except OSError:
        raise InputError("Cannot read a configuration file.") from None
    if len(raw) > MAX_CONFIG_BYTES:
        raise InputError("Configuration exceeds the 256 KiB limit.")
    try:
        text = raw.decode("utf-8-sig")
        # Aliases/anchors add no value to these deliberately small files and can
        # make recursion or expansion hide surprising configuration semantics.
        if any(isinstance(token, (yaml.AliasToken, yaml.AnchorToken)) for token in yaml.scan(text)):
            raise InputError("YAML anchors and aliases are not supported.")
        data = yaml.load(text, Loader=_StrictLoader)
    except (yaml.YAMLError, UnicodeError, RecursionError, ValueError) as exc:
        if isinstance(exc, InputError):
            raise
        raise InputError("Configuration is not valid supported YAML.") from None
    value = _mapping(data, "Configuration")
    if value.get("schema_version") != "1.0":
        raise InputError("Configuration schema_version must be the string '1.0'.")
    return value, hashlib.sha256(raw).hexdigest()


def _number(value: Any, what: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, Decimal, str)):
        raise InputError(f"{what} must be a nonnegative finite number.")
    try:
        number = Decimal(value)
    except (InvalidOperation, ValueError):
        raise InputError(f"{what} must be a nonnegative finite number.") from None
    if not number.is_finite() or number < 0 or number > Decimal("1e15"):
        raise InputError(f"{what} must be between zero and 1e15.")
    if number and (number < Decimal("1e-12") or len(number.as_tuple().digits) > 18):
        raise InputError(f"{what} must be zero or at least 1e-12, with at most 18 significant digits.")
    return number


@dataclass(frozen=True)
class PriceBook:
    as_of: str
    currency: str
    missing_cache: str
    models: dict[str, dict[str, Decimal]]
    sha256: str

    def lookup(self, provider: str | None, model: str | None) -> dict[str, Decimal] | None:
        if model is None:
            return None
        if provider and f"{provider}/{model}" in self.models:
            return self.models[f"{provider}/{model}"]
        return self.models.get(model)

    def metadata(self) -> dict[str, Any]:
        return {"as_of": self.as_of, "currency": self.currency,
                "sha256": self.sha256, "missing_cache": self.missing_cache}


def load_prices(path: Path | None) -> PriceBook | None:
    if path is None:
        return None
    data, digest = _read(path)
    _keys(data, {"schema_version", "as_of", "currency", "missing_cache", "models", "description"}, "Price file")
    as_of = data.get("as_of")
    if isinstance(as_of, date):
        as_of = as_of.isoformat()
    try:
        if not isinstance(as_of, str) or date.fromisoformat(as_of).isoformat() != as_of:
            raise ValueError
    except ValueError:
        raise InputError("Price file as_of must be an ISO date (YYYY-MM-DD).") from None
    currency = data.get("currency")
    if not isinstance(currency, str) or re.fullmatch(r"[A-Z]{3}", currency) is None:
        raise InputError("Price currency must be three uppercase letters.")
    missing = data.get("missing_cache", "unknown")
    if missing not in ("unknown", "zero"):
        raise InputError("Price missing_cache must be 'unknown' or 'zero'.")
    models = _mapping(data.get("models"), "Price models")
    if not models:
        raise InputError("Price models must contain at least one exact model identifier.")
    rates = {}
    for name, entry in models.items():
        if not name.strip() or len(name) > 512:
            raise InputError("Price model identifiers must contain 1 to 512 characters.")
        entry = _mapping(entry, "Model prices")
        _keys(entry, RATE_KEYS, "Model prices")
        if not {"input_per_million", "output_per_million"} <= entry.keys():
            raise InputError("Each model needs input_per_million and output_per_million.")
        rates[name] = {key: _number(value, "Token price") for key, value in entry.items()}
    return PriceBook(as_of, currency, missing, rates, digest)


@dataclass(frozen=True)
class Policy:
    minimum_samples: int
    allow_single_sample: bool
    unmatched_tasks: str
    limits: dict[str, dict[str, Decimal]]
    sha256: str | None = None

    @property
    def required_samples(self) -> int:
        return 1 if self.allow_single_sample else self.minimum_samples

    def as_dict(self) -> dict[str, Any]:
        return {"schema_version": "1.0", "minimum_samples": self.minimum_samples,
                "allow_single_sample": self.allow_single_sample,
                "effective_minimum_samples": self.required_samples,
                "unmatched_tasks": self.unmatched_tasks, "limits": self.limits,
                "sha256": self.sha256}


def load_policy(path: Path | None) -> Policy:
    if path is None:
        return Policy(3, False, "inconclusive", {
            "cost": {"max_increase_pct": Decimal(15)},
            "model_calls": {"max": Decimal(40)},
        })
    data, digest = _read(path)
    _keys(data, {"schema_version", "minimum_samples", "allow_single_sample", "unmatched_tasks", "limits", "description"}, "Policy")
    minimum = data.get("minimum_samples", 3)
    if isinstance(minimum, bool) or not isinstance(minimum, int) or not 2 <= minimum <= 10000:
        raise InputError("Policy minimum_samples must be an integer between 2 and 10000; use allow_single_sample to opt in to one sample.")
    single = data.get("allow_single_sample", False)
    if not isinstance(single, bool):
        raise InputError("Policy allow_single_sample must be a boolean.")
    unmatched = data.get("unmatched_tasks", "inconclusive")
    if unmatched not in ("inconclusive", "ignore"):
        raise InputError("Policy unmatched_tasks must be 'inconclusive' or 'ignore'.")
    limits = _mapping(data.get("limits"), "Policy limits")
    if not limits:
        raise InputError("Policy needs at least one budget limit.")
    _keys(limits, set(ALL_METRICS), "Policy limits")
    normalized = {}
    for metric, rules in limits.items():
        rules = _mapping(rules, "Metric limits")
        _keys(rules, {"max", "max_increase_pct"}, "Metric limits")
        if not rules:
            raise InputError("Every metric budget needs max or max_increase_pct.")
        normalized[metric] = {key: _number(value, "Budget limit") for key, value in rules.items()}
    return Policy(minimum, single, unmatched, normalized, digest)

