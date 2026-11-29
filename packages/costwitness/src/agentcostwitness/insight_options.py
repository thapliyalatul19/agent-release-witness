# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Settings of the session insights: thresholds, the quiet-time rule and the cost-weight table.

Every default here is a documented assumption of this tool, not a provider fact. The weights are
relative to the price of one plain input token and exist only to compare cache choices; prices and
cache lifetimes differ by provider, plan and date. Pass your own with ``--cost-weights``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .model import InputError

WEIGHT_KEYS = ("input", "output", "write_5m", "write_1h", "read")


@dataclass(frozen=True)
class CostWeights:
    """Price of each token kind in units of one plain input token."""

    input: float = 1.0
    output: float = 5.0
    write_5m: float = 1.25
    write_1h: float = 2.0
    read: float = 0.1

    @staticmethod
    def parse(text: str | None) -> "CostWeights":
        if not text:
            return CostWeights()
        values: dict[str, float] = {}
        for part in text.split(","):
            name, sep, raw = part.partition("=")
            name = name.strip()
            if not sep or name not in WEIGHT_KEYS or name in values:
                raise InputError("--cost-weights must be NAME=NUMBER pairs from: " + ", ".join(WEIGHT_KEYS) + ".")
            try:
                number = float(raw)
            except ValueError:
                raise InputError("--cost-weights values must be numbers.") from None
            if not 0 <= number <= 1000 or number != number:
                raise InputError("--cost-weights values must be between 0 and 1000.")
            values[name] = number
        return CostWeights(**values)

    def as_dict(self) -> dict[str, float]:
        return {key: getattr(self, key) for key in WEIGHT_KEYS}

    def line(self) -> str:
        return ("cost weights (documented default, not a provider fact; units of one plain input token): "
                + ", ".join(f"{k.replace('_', ' ')} {getattr(self, k):g}" for k in WEIGHT_KEYS))


@dataclass(frozen=True)
class InsightOptions:
    context_threshold: int = 250_000
    wait_threshold_s: float = 300.0
    quiet_gap_minutes: float = 20.0
    cache_ttl_short_s: float = 300.0
    cache_ttl_long_s: float = 3600.0
    short_session_calls: int = 3
    min_rewrite_tokens: int = 10_000
    chars_per_token: float = 3.6
    top: int = 5
    weights: CostWeights = field(default_factory=CostWeights)

    def __post_init__(self) -> None:
        if self.context_threshold < 1:
            raise InputError("--context-threshold must be a positive number of tokens.")
        if self.wait_threshold_s <= 0:
            raise InputError("--wait-threshold must be a positive number of seconds.")
        if self.quiet_gap_minutes < 0:
            raise InputError("--quiet-gap must not be negative (0 turns quiet-time removal off).")
        if not 0 < self.cache_ttl_short_s < self.cache_ttl_long_s:
            raise InputError("The short cache lifetime must be positive and shorter than the long one.")
        if self.short_session_calls < 1:
            raise InputError("--short-session-calls must be at least 1.")
        if self.chars_per_token <= 0:
            raise InputError("--chars-per-token must be positive.")

    def as_dict(self) -> dict:
        return {"context_threshold_tokens": self.context_threshold, "wait_threshold_seconds": self.wait_threshold_s,
                "quiet_gap_minutes": self.quiet_gap_minutes, "cache_lifetime_short_seconds": self.cache_ttl_short_s,
                "cache_lifetime_long_seconds": self.cache_ttl_long_s, "short_session_calls": self.short_session_calls,
                "min_rewrite_tokens": self.min_rewrite_tokens, "chars_per_token": self.chars_per_token,
                "cost_weights": self.weights.as_dict(),
                "cost_weights_note": "documented default, not a provider fact; override with --cost-weights"}


def add_insight_arguments(parser) -> None:
    """The flags shared by ``summary`` and ``compare``."""
    group = parser.add_argument_group("session insights (Claude Code transcripts)")
    group.add_argument("--context-threshold", type=int, default=250_000, metavar="TOKENS", help="Context size per model call that counts as long (default: 250000).")
    group.add_argument("--wait-threshold", type=float, default=300.0, metavar="SECONDS", help="Tool calls at least this long count as waiting inside a turn, after quiet time is removed (default: 300).")
    group.add_argument("--quiet-gap", type=float, default=20.0, metavar="MINUTES", help="Spans of at least this many minutes in which no scanned session recorded anything are quiet time and are removed from durations; 0 turns it off (default: 20).")
    group.add_argument("--cache-lifetimes", default="300,3600", metavar="SHORT,LONG", help="Short and long cache lifetimes in seconds (default: 300,3600).")
    group.add_argument("--short-session-calls", type=int, default=3, metavar="N", help="Sessions of at most N model calls count as short (default: 3).")
    group.add_argument("--chars-per-token", type=float, default=3.6, metavar="N", help="Characters per token used to estimate tokens from text length (default: 3.6).")
    group.add_argument("--cost-weights", default=None, metavar="LIST", help="Override the cost weights, for example write_1h=2,write_5m=1.25,read=0.1,input=1,output=5. A documented default, not a provider fact.")


_LIFETIMES = re.compile(r"\s*(\d+(?:\.\d+)?)\s*,\s*(\d+(?:\.\d+)?)\s*\Z")


def options_from_args(args, *, top: int = 5) -> InsightOptions:
    match = _LIFETIMES.match(args.cache_lifetimes or "")
    if not match:
        raise InputError("--cache-lifetimes must look like 300,3600.")
    return InsightOptions(context_threshold=args.context_threshold, wait_threshold_s=args.wait_threshold,
                          quiet_gap_minutes=args.quiet_gap, cache_ttl_short_s=float(match.group(1)),
                          cache_ttl_long_s=float(match.group(2)), short_session_calls=args.short_session_calls,
                          chars_per_token=args.chars_per_token, top=max(0, top),
                          weights=CostWeights.parse(args.cost_weights))
