# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""The demo is the acceptance test: a real MCP server, a real client, the real tap."""
import subprocess
import sys

import pytest

from statewitness import demo
from statewitness.cli import main

needs_mcp = pytest.mark.requires_mcp


def test_there_is_one_scenario_per_agent_side_verdict():
    assert len(demo.SCENARIOS) == 8
    assert {s.verdict.value for s in demo.SCENARIOS} == {
        "VERIFIED", "FALSE_SUCCESS", "SIDE_EFFECTS", "FALSE_FAILURE", "DIRTY_FAILURE", "HONEST_FAILURE",
    }


@needs_mcp
@pytest.mark.parametrize("scenario", demo.SCENARIOS, ids=lambda s: s.name)
def test_scenario_gives_its_verdict_and_cause(scenario, tmp_path):
    result = demo.run_scenario(scenario, tmp_path)
    assert result.error is None
    assert result.verdict is scenario.verdict, result.summary()
    assert demo.causes_of(result) == scenario.causes, result.summary()
    assert result.calls, "the tap recorded no tool calls"
    assert result.calls[0].tool == "get_order" and result.calls[0].ok


@needs_mcp
def test_collateral_scenario_names_exactly_the_extra_refund(tmp_path):
    result = demo.run_scenario(demo.BY_NAME["collateral"], tmp_path)
    assert sorted(row.path for row in result.unexpected) == [
        "db/orders/1003/refunded_cents",
        "db/orders/1003/status",
        "db/refunds/2",
        "outbox/email-0002.json",
    ]


@needs_mcp
def test_demo_command_runs_one_scenario_and_writes_html(tmp_path, capsys):
    code = main(["demo", "--scenario", "error-ignored", "--workdir", str(tmp_path / "w"),
                 "--html", str(tmp_path / "h"), "--no-color"])
    out = capsys.readouterr().out
    assert code == 1
    assert "Verdict: FALSE_SUCCESS (exit 1)" in out and "[tool_error_ignored]" in out
    assert (tmp_path / "h" / "error-ignored.html").read_text(encoding="utf-8").startswith("<!doctype html>")
    assert (tmp_path / "w" / "error-ignored" / "calls.jsonl").exists()


@needs_mcp
def test_demo_agent_works_without_the_tap(tmp_path):
    from statewitness.demo import shop_server

    shop_server.seed(tmp_path / "shop.db", tmp_path / "outbox")
    cmd = [sys.executable, str(demo.HERE / "shop_agent.py"), "--workdir", str(tmp_path), "--no-tap"]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0 and "DONE: refunded order 1001" in proc.stdout
    assert (tmp_path / "outbox" / "email-0001.json").exists()


def test_demo_list_and_unknown_scenario(capsys):
    assert main(["demo", "--list"]) == 0
    out = capsys.readouterr().out
    assert all(s.name in out for s in demo.SCENARIOS)
    assert main(["demo", "--scenario", "nope"]) == 64


def test_demo_export_copies_runnable_files(tmp_path, capsys):
    assert main(["demo", "--export", str(tmp_path / "x")]) == 0
    assert sorted(p.name for p in (tmp_path / "x").iterdir()) == ["refund.yaml", "shop_agent.py", "shop_server.py"]
    seeded = subprocess.run([sys.executable, "shop_server.py", "--seed"], cwd=tmp_path / "x", capture_output=True,
                            text=True, timeout=60)
    assert seeded.returncode == 0 and (tmp_path / "x" / "shop.db").exists()
    assert main(["validate", str(tmp_path / "x" / "refund.yaml")]) == 0


def test_seed_resets_an_existing_shop(tmp_path):
    from statewitness.demo import shop_server

    shop_server.seed(tmp_path / "shop.db", tmp_path / "outbox")
    (tmp_path / "outbox" / "email-0001.json").write_text("{}", encoding="utf-8")
    (tmp_path / "outbox" / "keep.txt").write_text("mine", encoding="utf-8")
    shop_server.seed(tmp_path / "shop.db", tmp_path / "outbox")
    assert [p.name for p in (tmp_path / "outbox").iterdir()] == ["keep.txt"]
