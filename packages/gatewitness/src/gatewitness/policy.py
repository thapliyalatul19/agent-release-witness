# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""The policy file: which evidence a release needs and what blocks it.

Every unknown key is an error. A typo such as ``requried: false`` must stop
the run. If it were ignored, the gate would quietly check less than the
author meant.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

from .model import RANK
from .readers import KINDS

DEFAULT_MAX_WAIVER_DAYS = 90
FAIL_ON = ("high", "medium", "low")

_TOP_KEYS = {"release", "fail_on", "max_age_hours", "max_waiver_days", "checks", "waivers"}
_CHECK_KEYS = {"id", "kind", "files", "required", "min_files", "fail_on", "max_age_hours", "severity"}
_WAIVER_KEYS = {"check", "code", "subject", "reason", "owner", "expires"}


class PolicyError(Exception):
    """The policy file is missing, malformed or asks for something impossible."""


@dataclass
class Check:
    id: str
    files: List[str]
    kind: Optional[str] = None
    required: bool = True
    min_files: int = 1
    fail_on: str = "high"
    max_age_hours: Optional[float] = None
    severity: Dict[str, str] = field(default_factory=dict)


@dataclass
class Waiver:
    check: str
    code: str
    subject: str
    reason: str
    owner: str
    expires: date


@dataclass
class Policy:
    path: str
    sha256: str
    release: str
    checks: List[Check]
    waivers: List[Waiver]
    max_waiver_days: int = DEFAULT_MAX_WAIVER_DAYS


def _unknown(found: dict, allowed: set, where: str) -> None:
    extra = sorted(str(k) for k in found if k not in allowed)
    if extra:
        raise PolicyError(f"{where}: unknown key {', '.join(extra)}. Allowed: {', '.join(sorted(allowed))}")


def _fail_on(value: Any, where: str) -> str:
    if value not in FAIL_ON:
        raise PolicyError(f"{where}: fail_on must be one of {', '.join(FAIL_ON)}, found {value!r}")
    return value


def _hours(value: Any, where: str) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        raise PolicyError(f"{where}: max_age_hours must be a number above 0, found {value!r}")
    return float(value)


def _text(item: dict, key: str, where: str) -> str:
    value = item.get(key)
    if not isinstance(value, str) or not value.strip():
        raise PolicyError(f"{where}: `{key}` is required and must be text")
    return value.strip()


def _day(value: Any, where: str) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value.strip())
        except ValueError:
            pass
    raise PolicyError(f"{where}: `expires` is required and must be a date such as 2026-12-31, found {value!r}")


def parse_policy(data: Any, path: str = "", sha256: str = "") -> Policy:
    if not isinstance(data, dict):
        raise PolicyError("the policy must be a mapping with a `checks` list")
    _unknown(data, _TOP_KEYS, "policy")

    default_fail = _fail_on(data.get("fail_on", "high"), "policy")
    default_age = _hours(data.get("max_age_hours"), "policy")
    max_days = data.get("max_waiver_days", DEFAULT_MAX_WAIVER_DAYS)
    if isinstance(max_days, bool) or not isinstance(max_days, int) or max_days < 1:
        raise PolicyError(f"policy: max_waiver_days must be a whole number above 0, found {max_days!r}")

    raw_checks = data.get("checks")
    if not isinstance(raw_checks, list) or not raw_checks:
        raise PolicyError("policy: `checks` must be a list with at least one check")
    checks: List[Check] = []
    seen = set()
    for number, item in enumerate(raw_checks, 1):
        where = f"check {number}"
        if not isinstance(item, dict):
            raise PolicyError(f"{where}: must be a mapping")
        _unknown(item, _CHECK_KEYS, where)
        ident = _text(item, "id", where)
        where = f"check `{ident}`"
        if ident in seen:
            raise PolicyError(f"{where}: this id is used twice")
        seen.add(ident)
        files = item.get("files")
        if isinstance(files, str):
            files = [files]
        if not isinstance(files, list) or not files or not all(isinstance(f, str) and f.strip() for f in files):
            raise PolicyError(f"{where}: `files` must be a path, a glob, or a list of them")
        kind = item.get("kind")
        if kind is not None and kind not in KINDS:
            raise PolicyError(f"{where}: unknown kind {kind!r}. Known kinds: {', '.join(KINDS)}")
        required = item.get("required", True)
        if not isinstance(required, bool):
            raise PolicyError(f"{where}: `required` must be true or false")
        min_files = item.get("min_files", 1)
        if isinstance(min_files, bool) or not isinstance(min_files, int) or min_files < 1:
            raise PolicyError(f"{where}: min_files must be a whole number above 0")
        overrides = item.get("severity", {})
        if not isinstance(overrides, dict):
            raise PolicyError(f"{where}: `severity` must map a finding code to a level")
        for code, level in overrides.items():
            if level not in RANK:
                raise PolicyError(f"{where}: severity for {code} must be one of {', '.join(RANK)}, found {level!r}")
        age = _hours(item["max_age_hours"], where) if "max_age_hours" in item else default_age
        checks.append(
            Check(
                id=ident,
                files=[f.strip() for f in files],
                kind=kind,
                required=required,
                min_files=min_files,
                fail_on=_fail_on(item.get("fail_on", default_fail), where),
                max_age_hours=age,
                severity={str(k): v for k, v in overrides.items()},
            )
        )

    raw_waivers = data.get("waivers") or []
    if not isinstance(raw_waivers, list):
        raise PolicyError("policy: `waivers` must be a list")
    waivers: List[Waiver] = []
    for number, item in enumerate(raw_waivers, 1):
        where = f"waiver {number}"
        if not isinstance(item, dict):
            raise PolicyError(f"{where}: must be a mapping")
        _unknown(item, _WAIVER_KEYS, where)
        check = _text(item, "check", where)
        if check not in seen:
            raise PolicyError(f"{where}: check `{check}` is not defined in this policy")
        subject = item.get("subject", "*")
        if not isinstance(subject, str) or not subject.strip():
            raise PolicyError(f"{where}: `subject` must be text when given")
        waivers.append(
            Waiver(
                check=check,
                code=_text(item, "code", where),
                subject=subject.strip(),
                reason=_text(item, "reason", where),
                owner=_text(item, "owner", where),
                expires=_day(item.get("expires"), where),
            )
        )

    release = data.get("release", "")
    if not isinstance(release, (str, int, float)):
        raise PolicyError("policy: `release` must be text")
    return Policy(path=path, sha256=sha256, release=str(release), checks=checks, waivers=waivers, max_waiver_days=max_days)


def load_policy(path: Any) -> Policy:
    path = Path(path)
    try:
        blob = path.read_bytes()
    except OSError as error:
        raise PolicyError(f"cannot read {path} ({error.strerror or error})") from None
    try:
        text = blob.decode("utf-8-sig")
        data = json.loads(text) if path.suffix.lower() == ".json" else yaml.safe_load(text)
    except (UnicodeDecodeError, ValueError, yaml.YAMLError) as error:
        raise PolicyError(f"{path} is not valid {'JSON' if path.suffix.lower() == '.json' else 'YAML'}: {error}") from None
    return parse_policy(data, str(path), hashlib.sha256(blob).hexdigest())
