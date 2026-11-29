# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""The command line: exit codes, files written, and the three helper commands."""

from __future__ import annotations

import json
import subprocess
import sys

import pytest
import yaml

from conftest import sample, write
from gatewitness import __version__
from gatewitness.cli import main

POLICY = "checks:\n  - id: outcome\n    kind: statewitness\n    files: evidence/sw.json\n"


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    write(tmp_path / "gatewitness.yaml", POLICY)

    def put(name, source):
        target = tmp_path / "evidence" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(sample(source).read_bytes())

    return tmp_path, put


def run(*args):
    return main([str(a) for a in args])


@pytest.mark.parametrize(
    "source, code, word",
    [("statewitness-honest.json", 0, "PASS"), ("statewitness-error-ignored.json", 1, "BLOCKED"), (None, 2, "INCOMPLETE")],
)
def test_check_exit_codes(folder, capsys, source, code, word):
    root, put = folder
    if source:
        put("sw.json", source)
    assert run("check", root / "gatewitness.yaml", "--today", "2026-11-18") == code
    out = capsys.readouterr().out
    assert out.startswith(f"GateWitness: {word}\n")
    assert out.rstrip().endswith(f"Exit code {code}.")


def test_check_writes_every_report(folder, capsys):
    root, put = folder
    put("sw.json", "statewitness-error-ignored.json")
    out = root / "out" / "deep"
    code = run("check", root / "gatewitness.yaml", "--json", out / "d.json", "--md", out / "d.md", "--html", out / "d.html", "--junit", out / "d.xml")
    assert code == 1
    assert json.loads((out / "d.json").read_text(encoding="utf-8"))["verdict"] == "BLOCKED"
    assert (out / "d.md").read_text(encoding="utf-8").startswith("## ❌")
    assert (out / "d.html").read_text(encoding="utf-8").startswith("<!doctype html>")
    assert "<testsuite" in (out / "d.xml").read_text(encoding="utf-8")
    assert b"\r\n" not in (out / "d.json").read_bytes()


def test_step_summary(folder, monkeypatch, capsys):
    root, put = folder
    put("sw.json", "statewitness-honest.json")
    summary = root / "summary.md"
    summary.write_text("earlier step\n", encoding="utf-8")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    assert run("check", root / "gatewitness.yaml") == 0
    text = summary.read_text(encoding="utf-8")
    assert text.startswith("earlier step\n")
    assert "## ✅ GateWitness: PASS" in text
    assert run("check", root / "gatewitness.yaml", "--no-step-summary") == 0
    assert summary.read_text(encoding="utf-8") == text


def test_root_and_today(folder, capsys):
    root, put = folder
    put("sw.json", "statewitness-honest.json")
    elsewhere = write(root / "policies" / "p.yaml", POLICY.replace("files:", "max_age_hours: 24\n    files:"))
    assert run("check", elsewhere) == 2
    assert run("check", elsewhere, "--root", root, "--today", "2026-11-18") == 0
    assert run("check", elsewhere, "--root", root, "--today", "2026-12-25") == 2
    assert "STALE_EVIDENCE" in capsys.readouterr().out


@pytest.mark.parametrize(
    "args, message",
    [
        (["check", "absent.yaml"], "cannot read"),
        (["check", "{policy}", "--today", "tomorrow"], "--today must be a date"),
        (["check"], None),
        (["nonsense"], None),
        ([], None),
    ],
)
def test_usage_errors_exit_64(folder, capsys, args, message):
    root, _ = folder
    args = [a.replace("{policy}", str(root / "gatewitness.yaml")) for a in args]
    assert main(args) == 64
    if message:
        assert message in capsys.readouterr().err


def test_a_policy_typo_exits_64(folder, capsys):
    root, put = folder
    put("sw.json", "statewitness-honest.json")
    write(root / "gatewitness.yaml", POLICY + "    requried: false\n")
    assert run("check", root / "gatewitness.yaml") == 64
    assert "unknown key requried" in capsys.readouterr().err


def test_version_and_help(capsys):
    assert main(["--version"]) == 0
    assert capsys.readouterr().out.strip() == f"gatewitness {__version__}"
    assert main(["--help"]) == 0
    assert "check" in capsys.readouterr().out


def test_inspect(folder, capsys):
    root, put = folder
    put("gw.json", "grantwitness-team-allowlist.json")
    write(root / "evidence" / "junk.json", "{}")
    assert run("inspect", root / "evidence" / "gw.json") == 0
    out = capsys.readouterr().out
    assert "written by  GrantWitness (kind: grantwitness)" in out
    assert "its verdict FAIL" in out
    assert "high    UNGRANTED_CALL [send_email]:" in out
    assert run("inspect", root / "evidence" / "gw.json", root / "evidence" / "junk.json") == 64
    assert "NOT USABLE: not a format" in capsys.readouterr().out


def test_formats(capsys):
    assert main(["formats"]) == 0
    out = capsys.readouterr().out
    for kind in ("statewitness", "grantwitness", "callwitness", "incident-forensics", "aiops-pack", "witness-result", "junit"):
        assert f"  {kind} " in out


def test_init_writes_a_policy_that_runs(folder, capsys):
    root, put = folder
    (root / "gatewitness.yaml").unlink()
    put("sw.json", "statewitness-honest.json")
    put("nested/gw.json", "grantwitness-suggested-allowlist.json")
    put("tests.xml", "aiops-junit.xml")
    write(root / "evidence" / "notes.json", '{"unrelated": true}')
    write(root / "evidence" / "readme.txt", "hello")
    assert run("init", root / "evidence", "-o", root / "gatewitness.yaml") == 0
    assert "3 checks over 3 files" in capsys.readouterr().out
    policy = yaml.safe_load((root / "gatewitness.yaml").read_text(encoding="utf-8"))
    assert [c["id"] for c in policy["checks"]] == ["statewitness", "grantwitness", "junit"]
    assert policy["checks"][1]["files"] == ["evidence/nested/gw.json"]
    assert run("check", root / "gatewitness.yaml") == 0

    assert run("init", root / "evidence", "-o", root / "gatewitness.yaml") == 64
    assert "--force" in capsys.readouterr().err
    assert run("init", root / "evidence", "-o", root / "gatewitness.yaml", "--force") == 0


def test_init_defaults_and_errors(folder, capsys):
    root, put = folder
    put("sw.json", "statewitness-honest.json")
    assert run("init", root / "evidence") == 0
    policy = yaml.safe_load((root / "evidence" / "gatewitness.yaml").read_text(encoding="utf-8"))
    assert policy["checks"][0]["files"] == ["sw.json"]
    assert run("check", root / "evidence" / "gatewitness.yaml") == 0
    empty = root / "empty"
    empty.mkdir()
    assert run("init", empty) == 64
    assert run("init", root / "nowhere") == 64


def test_init_skips_an_earlier_decision_file(folder, capsys):
    root, put = folder
    put("sw.json", "statewitness-honest.json")
    assert run("check", root / "gatewitness.yaml", "--json", root / "evidence" / "decision.json") == 0
    assert run("init", root / "evidence", "-o", root / "new.yaml") == 0
    assert "1 checks over 1 files" in capsys.readouterr().out


def test_module_entry_point(folder):
    root, put = folder
    put("sw.json", "statewitness-error-ignored.json")
    done = subprocess.run(
        [sys.executable, "-m", "gatewitness", "check", str(root / "gatewitness.yaml"), "--no-color"],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert done.returncode == 1
    assert "BLOCKED" in done.stdout


def test_output_survives_a_narrow_console_encoding(folder):
    root, put = folder
    put("sw.json", "statewitness-honest.json")
    write(root / "gatewitness.yaml", "release: café ✓\n" + POLICY)
    done = subprocess.run(
        [sys.executable, "-m", "gatewitness", "check", str(root / "gatewitness.yaml")],
        capture_output=True,
        env={**__import__("os").environ, "PYTHONIOENCODING": "ascii"},
    )
    assert done.returncode == 0
    assert b"PASS" in done.stdout
