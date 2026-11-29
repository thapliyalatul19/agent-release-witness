# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""The README and the policy reference must match what the tool really does."""

from __future__ import annotations

import io
import json
import re
import subprocess
import sys
from contextlib import redirect_stdout
from pathlib import Path

import pytest
import yaml

from gatewitness.cli import main
from gatewitness.policy import parse_policy
from gatewitness.readers import identify

ROOT = Path(__file__).resolve().parent.parent
README = (ROOT / "README.md").read_text(encoding="utf-8")
REFERENCE = (ROOT / "docs" / "policy-reference.md").read_text(encoding="utf-8")


def blocks(text, language):
    return re.findall(rf"```{language}\n(.*?)```", text, flags=re.S)


def run(args, cwd):
    done = subprocess.run([sys.executable, "-m", "gatewitness", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8")
    return done.stdout


def test_readme_demo_output_is_real(tmp_path):
    out = run(["demo", "--no-color"], tmp_path)
    assert out.strip() in [b.strip() for b in blocks(README, "text")]


def test_readme_blocked_release_output_is_real(tmp_path):
    run(["demo", "--no-color"], tmp_path)
    out = run(["check", "gatewitness-demo/2-broken/gatewitness.yaml", "--today", "2026-11-18"], tmp_path)
    assert out.startswith("GateWitness for refund-agent 1.4.0 (2-broken): BLOCKED")
    assert out.strip() in [b.strip() for b in blocks(README, "text")]


def test_readme_formats_output_is_real():
    buffer = io.StringIO()
    with redirect_stdout(buffer):
        main(["formats"])
    assert buffer.getvalue().strip() in [b.strip() for b in blocks(README, "text")]


def test_no_placeholders_left():
    assert "@@" not in README


@pytest.mark.parametrize("text", [README, REFERENCE], ids=["readme", "reference"])
def test_every_policy_example_loads(text):
    found = 0
    for block in blocks(text, "yaml"):
        data = yaml.safe_load(block)
        if isinstance(data, dict) and "checks" in data:
            parse_policy(data)
            found += 1
    assert found >= 1


def test_the_json_policy_example_loads():
    examples = [json.loads(b) for b in blocks(REFERENCE, "json")]
    assert examples
    for data in examples:
        parse_policy(data)


def test_the_contract_example_is_readable():
    examples = [json.loads(b) for b in blocks(README, "json")]
    assert examples and all(identify(e) == "witness-result" for e in examples)


def test_reference_lists_every_policy_key():
    from gatewitness import policy

    for key in policy._TOP_KEYS | policy._CHECK_KEYS | policy._WAIVER_KEYS:
        assert f"`{key}`" in REFERENCE, key


def test_docs_name_every_gap_code_and_exit_code():
    for code in ("MISSING_EVIDENCE", "UNREADABLE_EVIDENCE", "WRONG_KIND", "STALE_EVIDENCE", "INCONCLUSIVE_EVIDENCE"):
        assert code in REFERENCE
    for word in ("`PASS`", "`BLOCKED`", "`INCOMPLETE`", "Exit code 64"):
        assert word in README


def test_no_private_details_in_the_project():
    banned = ("C:\\Users", "C:/Users", "AppData", "@gmail", "/home/", "TODO", "FIXME")
    for path in ROOT.rglob("*"):
        if not path.is_file() or any(part in (".venv", ".venv314", "dist", ".git", "__pycache__", ".pytest_cache", "gatewitness-demo") for part in path.parts):
            continue
        if path.suffix in (".png", ".pyc") or path.name == "test_docs.py" or path.name == "test_demo.py":
            continue
        text = path.read_text(encoding="utf-8")
        for word in banned:
            assert word not in text, f"{word!r} in {path.relative_to(ROOT)}"
