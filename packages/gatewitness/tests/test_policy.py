# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""The policy file fails loudly. A silent typo would make the gate check less."""

from __future__ import annotations

import json
from datetime import date

import pytest

from conftest import write
from gatewitness.policy import PolicyError, load_policy, parse_policy

GOOD = {"checks": [{"id": "a", "files": "x.json"}]}


def bad(change, match):
    data = json.loads(json.dumps(GOOD))
    change(data)
    with pytest.raises(PolicyError, match=match):
        parse_policy(data)


def test_defaults():
    policy = parse_policy(GOOD)
    check = policy.checks[0]
    assert (check.required, check.min_files, check.fail_on, check.kind, check.max_age_hours) == (True, 1, "high", None, None)
    assert check.files == ["x.json"]
    assert policy.max_waiver_days == 90
    assert policy.waivers == []


def test_a_typo_in_a_key_is_an_error():
    bad(lambda d: d["checks"][0].update(requried=False), "unknown key requried")
    bad(lambda d: d.update(waiver=[]), "unknown key waiver")
    bad(lambda d: d.update(waivers=[{"check": "a", "code": "X", "reason": "r", "owner": "o", "expires": "2026-12-01", "until": 1}]), "unknown key until")


@pytest.mark.parametrize(
    "change, match",
    [
        (lambda d: d.update(checks=[]), "at least one check"),
        (lambda d: d.pop("checks"), "at least one check"),
        (lambda d: d["checks"].append({"id": "a", "files": "y"}), "used twice"),
        (lambda d: d["checks"][0].pop("id"), "`id` is required"),
        (lambda d: d["checks"][0].update(files=[]), "`files` must be"),
        (lambda d: d["checks"][0].update(files=[1]), "`files` must be"),
        (lambda d: d["checks"][0].update(kind="pytest"), "unknown kind"),
        (lambda d: d["checks"][0].update(required="no"), "true or false"),
        (lambda d: d["checks"][0].update(min_files=0), "min_files"),
        (lambda d: d["checks"][0].update(fail_on="critical"), "fail_on must be"),
        (lambda d: d.update(fail_on="info"), "fail_on must be"),
        (lambda d: d["checks"][0].update(max_age_hours=0), "max_age_hours"),
        (lambda d: d["checks"][0].update(max_age_hours=True), "max_age_hours"),
        (lambda d: d["checks"][0].update(severity={"X": "severe"}), "severity for X"),
        (lambda d: d["checks"][0].update(severity=["X"]), "`severity` must map"),
        (lambda d: d.update(max_waiver_days=0), "max_waiver_days"),
        (lambda d: d.update(waivers={}), None),
        (lambda d: d.update(waivers="none"), "`waivers` must be a list"),
        (lambda d: d.update(release=["a"]), "`release` must be text"),
        (lambda d: d["checks"].append("x"), "must be a mapping"),
    ],
)
def test_bad_policies(change, match):
    if match is None:
        data = json.loads(json.dumps(GOOD))
        change(data)
        assert parse_policy(data).waivers == []  # an empty mapping is "no waivers"
    else:
        bad(change, match)


WAIVER = {"check": "a", "code": "X", "reason": "because", "owner": "someone", "expires": "2026-12-01"}


@pytest.mark.parametrize("field", ["check", "code", "reason", "owner"])
def test_a_waiver_needs_every_field(field):
    waiver = dict(WAIVER)
    del waiver[field]
    bad(lambda d: d.update(waivers=[waiver]), f"`{field}` is required")
    bad(lambda d: d.update(waivers=[dict(WAIVER, **{field: "  "})]), f"`{field}` is required")


@pytest.mark.parametrize("value", [None, "", "soon", "2026-13-40", 20261201])
def test_a_waiver_needs_a_real_expiry_date(value):
    waiver = dict(WAIVER, expires=value)
    bad(lambda d: d.update(waivers=[waiver]), "`expires` is required")


def test_a_waiver_must_name_a_defined_check():
    bad(lambda d: d.update(waivers=[dict(WAIVER, check="nope")]), "not defined")
    bad(lambda d: d.update(waivers=[dict(WAIVER, subject="")]), "`subject` must be text")
    bad(lambda d: d.update(waivers=["x"]), "must be a mapping")


def test_waiver_parsed():
    policy = parse_policy(dict(GOOD, waivers=[WAIVER]))
    waiver = policy.waivers[0]
    assert waiver.expires == date(2026, 12, 1)
    assert waiver.subject == "*"


def test_not_a_mapping():
    with pytest.raises(PolicyError, match="must be a mapping"):
        parse_policy(["checks"])


def test_load_yaml_json_and_errors(tmp_path):
    text = "release: 1.2\nchecks:\n  - id: a\n    files: [x.json, y.json]\nwaivers:\n  - {check: a, code: X, reason: r, owner: o, expires: 2026-12-01}\n"
    policy = load_policy(write(tmp_path / "p.yaml", text))
    assert policy.release == "1.2"
    assert policy.checks[0].files == ["x.json", "y.json"]
    assert policy.waivers[0].expires == date(2026, 12, 1)  # YAML reads a bare date as a date
    assert len(policy.sha256) == 64

    assert load_policy(write(tmp_path / "p.json", json.dumps(GOOD))).checks[0].id == "a"
    with pytest.raises(PolicyError, match="not valid YAML"):
        load_policy(write(tmp_path / "bad.yaml", "checks: [unclosed"))
    with pytest.raises(PolicyError, match="not valid JSON"):
        load_policy(write(tmp_path / "bad.json", "{"))
    with pytest.raises(PolicyError, match="cannot read"):
        load_policy(tmp_path / "absent.yaml")
    with pytest.raises(PolicyError, match="must be a mapping"):
        load_policy(write(tmp_path / "empty.yaml", ""))
