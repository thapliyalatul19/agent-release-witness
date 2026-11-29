# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""The demo end to end, and the samples it is built from."""

from __future__ import annotations

import json
import subprocess
import sys

from gatewitness.cli import main
from gatewitness.demo import DEMO_NOW, RELEASES, SAMPLES, run_all, run_release


def test_every_release_gives_its_expected_verdict(tmp_path):
    decisions = run_all(tmp_path)
    assert [d.verdict for d in decisions] == [r.expected for r in RELEASES]
    assert [d.exit_code for d in decisions] == [0, 1, 2, 0, 1]


def test_the_broken_release_blocks_for_the_four_stated_reasons(tmp_path):
    decision = run_release(RELEASES[1], tmp_path)
    blocking = {(r.check.id, j.finding.code) for r in decision.checks for j in r.blocking}
    assert blocking == {
        ("outcome", "FALSE_SUCCESS"),
        ("permissions", "UNGRANTED_CALL"),
        ("permissions", "LIMIT_EXCEEDED"),
        ("mcp-upgrade", "CALL_REGRESSION"),
        ("incident-replay", "multiple_records_observed"),
    }
    assert sum(len(r.blocking) for r in decision.checks) == 6


def test_the_demo_writes_its_files(tmp_path):
    run_all(tmp_path)
    for release in RELEASES:
        folder = tmp_path / release.name
        assert (folder / "gatewitness.yaml").is_file()
        assert (folder / "decision.html").read_text(encoding="utf-8").startswith("<!doctype html>")
        assert json.loads((folder / "decision.json").read_text(encoding="utf-8"))["verdict"] == release.expected
    assert not (tmp_path / "3-missing" / "evidence" / "statewitness-refund.json").exists()
    assert (tmp_path / "1-clean" / "evidence" / "statewitness-refund.json").exists()


def test_the_demo_is_the_same_on_every_run(tmp_path):
    first = [json.dumps(json.loads((p).read_text(encoding="utf-8")), sort_keys=True) for p in sorted(_decisions(tmp_path / "a"))]
    second = [json.dumps(json.loads((p).read_text(encoding="utf-8")), sort_keys=True) for p in sorted(_decisions(tmp_path / "b"))]
    assert first == second
    assert DEMO_NOW.isoformat() == "2026-11-18T12:00:00+00:00"


def _decisions(out):
    run_all(out)
    return out.glob("*/decision.json")


def test_demo_command(tmp_path, capsys):
    assert main(["demo", "--out", str(tmp_path / "d"), "--no-color"]) == 0
    out = capsys.readouterr().out
    assert "5 of 5 releases gave the expected verdict." in out
    assert "\033[" not in out


def test_demo_from_another_folder(tmp_path):
    done = subprocess.run([sys.executable, "-m", "gatewitness", "demo", "--no-color"], cwd=tmp_path, capture_output=True, text=True, encoding="utf-8")
    assert done.returncode == 0, done.stderr
    assert (tmp_path / "gatewitness-demo" / "2-broken" / "decision.html").is_file()
    again = subprocess.run(
        [sys.executable, "-m", "gatewitness", "check", "gatewitness-demo/2-broken/gatewitness.yaml", "--today", "2026-11-18"],
        cwd=tmp_path,
        capture_output=True,
    )
    assert again.returncode == 1


def test_samples_hold_no_local_paths_or_addresses():
    for path in SAMPLES.iterdir():
        text = path.read_text(encoding="utf-8")
        for banned in ("C:\\\\", "/Users/", "/home/", "AppData", "@gmail", "@outlook"):
            assert banned not in text, f"{banned} in {path.name}"
    assert len(list(SAMPLES.iterdir())) == 19
