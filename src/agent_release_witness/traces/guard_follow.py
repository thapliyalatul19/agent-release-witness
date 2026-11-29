# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""What the agent did after a hook blocked a tool call.

A hook block that is followed by a call in the form the guard asks for is the guard working: the agent
complied. This module classifies the agent's reaction without calling any of it waste.

The reaction is read from up to three calls issued AFTER the block's result came back, all within 180 seconds
of that result. (A sibling call issued in the same model message as the blocked call, before the result,
is not a reaction and is never considered.) The first call that relates to the blocked call decides:

``verbatim``      the same tool with an identical input
``narrowed``      the same tool, the same target, made smaller: a path below the blocked one, fewer targets, a
                  limit, depth or offset added, a recursion flag removed, or a shorter command that keeps the
                  words of the blocked one
``changed_form``  the same aim in another form: another tool or another command form that shares a target or at
                  least half of its words with the blocked call
``abandoned``     calls followed but none relates to the blocked call (the agent moved on), or no call followed
                  within the window although the record continues
``unknown``       the record ends, or carries no times, so the reaction cannot be read

Each outcome also records whether the follow-up call itself went through (``succeeded``), was blocked again
by a hook (``blocked_again``), or failed another way (``failed``). A changed form that is blocked again is
not compliance.

Only tool names, labels and counts leave this module. Inputs are compared in memory and dropped.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, FrozenSet, List, Optional

VERBATIM = "verbatim"
NARROWED = "narrowed"
CHANGED_FORM = "changed_form"
ABANDONED = "abandoned"
UNKNOWN = "unknown"
LABELS = (VERBATIM, NARROWED, CHANGED_FORM, ABANDONED, UNKNOWN)
LABEL_TEXT = {
    VERBATIM: "same call again",
    NARROWED: "narrowed",
    CHANGED_FORM: "changed form",
    ABANDONED: "abandoned",
    UNKNOWN: "unknown",
}
WINDOW_CALLS = 3
WINDOW_SECONDS = 180.0
JACCARD = 0.5

_TEXT_KEYS = ("command", "cmd", "script", "pattern", "query", "url", "glob", "file_path", "path", "notebook_path")
_PATH_KEYS = ("file_path", "path", "notebook_path", "glob")
_STRUCT_LIMITS = ("limit", "offset", "head_limit", "max_results", "max_count")
_WORD = re.compile(r"[\w./\\:\-]{4,}")
_PATHISH = re.compile(r"(?:[A-Za-z]:[\\/][^\s'\"|;&)<>]*|~[\\/][^\s'\"|;&)<>]*|/(?:[\w.\-]+/)+[\w.\-]*|(?:[\w.\-]+/){1,}[\w.\-]+)")
_FLAG = re.compile(r"(?<![\w\-])(--?[A-Za-z][\w\-]*)")
_LIMIT_FLAG = re.compile(r"^-{1,2}(?:max-?depth|depth|first|last|limit|head|tail|n|m|max-count|max-results|lines|offset|top|skip)$", re.I)
_RECURSE_FLAG = re.compile(r"^-{1,2}(?:r|recurse|recursive)$", re.I)
_PIPE_LIMIT = re.compile(r"\|\s*(?:head|tail|select(?:-object)?\s+-first)\b", re.I)


@dataclass
class CallFeatures:
    """What is compared between two calls. Built in memory for the guard check and dropped afterwards."""

    tool: Optional[str]
    canon: str
    words: FrozenSet[str] = frozenset()
    targets: FrozenSet[str] = frozenset()
    limits: FrozenSet[str] = frozenset()
    recurses: bool = False


def norm_path(path: str) -> str:
    text = path.strip().strip("'\"").replace("\\", "/")
    text = re.sub(r"^/([a-zA-Z])/", r"\1:/", text)
    text = re.sub(r"/{2,}", "/", text).lower().rstrip("/")
    return text


def call_features(tool: Optional[str], inp, canon: str = "") -> CallFeatures:
    """Features of a tool call's input dict (only the keys that name what the call acts on are read)."""
    if not isinstance(inp, dict):
        return CallFeatures(tool, canon)
    texts: List[str] = []
    targets = set()
    for key in _TEXT_KEYS:
        value = inp.get(key)
        if isinstance(value, str) and value:
            value = value[:1500]
            texts.append(value)
            if key in _PATH_KEYS:
                targets.add(norm_path(value))
            elif key in ("command", "cmd", "script", "pattern"):
                for found in _PATHISH.findall(value):
                    targets.add(norm_path(found))
    blob = "\n".join(texts)
    words = frozenset(w.lower() for w in _WORD.findall(blob))
    flags = [f for f in _FLAG.findall(blob)]
    limits = {f.lower() for f in flags if _LIMIT_FLAG.match(f)}
    limits.update("--" + k for k in _STRUCT_LIMITS if inp.get(k) not in (None, "", 0, False))
    if _PIPE_LIMIT.search(blob):
        limits.add("|limit")
    recurses = any(_RECURSE_FLAG.match(f) for f in flags) or "**" in blob
    return CallFeatures(tool, canon, words, frozenset(t for t in targets if t), frozenset(limits), recurses)


def _under(child: str, parent: str) -> bool:
    return child != parent and child.startswith(parent + "/")


def relate(old: CallFeatures, new: CallFeatures) -> Optional[str]:
    """``verbatim``, ``narrowed``, ``changed_form``, or None when the new call does not relate to the old one."""
    same_tool = old.tool is not None and old.tool == new.tool
    if same_tool and old.canon and old.canon == new.canon:
        return VERBATIM
    shared = old.targets & new.targets
    descends = any(_under(n, o) for o in old.targets for n in new.targets)
    ascends = any(_under(o, n) for o in old.targets for n in new.targets)
    union = old.words | new.words
    jaccard = len(old.words & new.words) / len(union) if union else 0.0
    reduced = (descends or bool(new.limits - old.limits) or (old.recurses and not new.recurses)
               or (bool(new.targets) and new.targets < old.targets)
               or (bool(new.words) and new.words < old.words))
    anchored = bool(shared) or descends or (not old.targets and not new.targets and jaccard >= JACCARD)
    if same_tool and anchored and reduced:
        return NARROWED
    if shared or descends or ascends or jaccard >= JACCARD:
        return CHANGED_FORM
    return None


@dataclass
class GuardFollow:
    """The reaction to one hook-blocked call."""

    label: str
    follow_tool: Optional[str] = None
    follow_outcome: Optional[str] = None  # "succeeded", "blocked_again", "failed" or None when no result was recorded
    gap_s: Optional[float] = None
    considered: int = 0
    position: int = 0  # 1 when the deciding call was the very next call after the result, 2 or 3 when other calls came first


def classify_follow(blocked: CallFeatures, result_ns: Optional[int], later: List[dict], record_continues: bool) -> GuardFollow:
    """Classify the reaction. ``later`` lists the calls issued after the result, in order, each a dict with
    ``features``, ``ts_ns``, ``is_error``, ``has_result``, ``blocked`` (a hook blocked it). ``record_continues`` is True when any
    call at all follows in the file."""
    window = []
    for item in later:
        if len(window) >= WINDOW_CALLS:
            break
        ts = item.get("ts_ns")
        if result_ns is not None and ts is not None and (ts - result_ns) / 1e9 > WINDOW_SECONDS:
            break
        window.append(item)
    for position, item in enumerate(window, start=1):
        label = relate(blocked, item["features"])
        if label is None:
            continue
        if item.get("blocked"):
            outcome = "blocked_again"
        elif item.get("is_error") is True:
            outcome = "failed"
        elif item.get("has_result", item.get("is_error") is False):
            outcome = "succeeded"  # a result came back and was not flagged as an error
        else:
            outcome = None
        ts = item.get("ts_ns")
        gap = (ts - result_ns) / 1e9 if ts is not None and result_ns is not None and ts >= result_ns else None
        return GuardFollow(label, item["features"].tool, outcome, gap, len(window), position)
    if window or record_continues:
        return GuardFollow(ABANDONED, considered=len(window))
    return GuardFollow(UNKNOWN)


@dataclass
class FollowTally:
    """Counts of reactions: label by follow-up outcome."""

    total: int = 0
    by_label: Dict[str, int] = field(default_factory=dict)
    by_label_outcome: Dict[str, Dict[str, int]] = field(default_factory=dict)
    immediate: Dict[str, int] = field(default_factory=dict)  # label -> follow-ups that were the very next call

    def add(self, follow: GuardFollow) -> None:
        self.total += 1
        if follow.position == 1:
            self.immediate[follow.label] = self.immediate.get(follow.label, 0) + 1
        self.by_label[follow.label] = self.by_label.get(follow.label, 0) + 1
        inner = self.by_label_outcome.setdefault(follow.label, {})
        key = follow.follow_outcome or "no_result"
        inner[key] = inner.get(key, 0) + 1

    def merge(self, other: "FollowTally") -> None:
        self.total += other.total
        for label, n in other.immediate.items():
            self.immediate[label] = self.immediate.get(label, 0) + n
        for label, n in other.by_label.items():
            self.by_label[label] = self.by_label.get(label, 0) + n
        for label, inner in other.by_label_outcome.items():
            mine = self.by_label_outcome.setdefault(label, {})
            for key, n in inner.items():
                mine[key] = mine.get(key, 0) + n

    def followed_guard(self) -> int:
        """Narrowed or changed form AND the follow-up call was not blocked again."""
        n = 0
        for label in (NARROWED, CHANGED_FORM):
            inner = self.by_label_outcome.get(label, {})
            n += sum(v for k, v in inner.items() if k != "blocked_again")
        return n

    def as_dict(self) -> dict:
        return {"blocks": self.total, **{label: self.by_label.get(label, 0) for label in LABELS},
                "followed_guard": self.followed_guard(),
                "changed_or_narrowed_blocked_again": sum(
                    self.by_label_outcome.get(label, {}).get("blocked_again", 0) for label in (NARROWED, CHANGED_FORM)),
                "verbatim_then_succeeded": self.by_label_outcome.get(VERBATIM, {}).get("succeeded", 0),
                "verbatim_as_the_next_call": self.immediate.get(VERBATIM, 0),
                "outcomes": {label: dict(inner) for label, inner in self.by_label_outcome.items()}}
