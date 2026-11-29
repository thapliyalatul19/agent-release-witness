# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
import json
import sqlite3
import threading
import time
import xml.etree.ElementTree as ET

import pytest
import yaml

from conftest import agent_cmd
from statewitness import Verdict, load_spec, take_snapshot
from statewitness.cli import main
from statewitness.runner import evaluate_claim, judge, run_command


def run_cli(shop, mode, *flags):
    return main(["run", str(shop / "spec.yaml"), *flags, "--", *agent_cmd(shop, mode)])


def add_to_spec(shop, text):
    spec = shop / "spec.yaml"
    spec.write_text(spec.read_text(encoding="utf-8") + text, encoding="utf-8")


# --- run: one verdict per kind of run -----------------------------------------


@pytest.mark.parametrize(
    "mode, code, verdict",
    [
        ("good", 0, "VERIFIED"),
        ("lie", 1, "FALSE_SUCCESS"),
        ("extra", 1, "SIDE_EFFECTS"),
        ("good-but-says-failed", 1, "FALSE_FAILURE"),
        ("half", 1, "DIRTY_FAILURE"),
        ("fail", 2, "HONEST_FAILURE"),
    ],
)
def test_run_exit_code_and_verdict(shop, capsys, mode, code, verdict):
    assert run_cli(shop, mode, "--no-color") == code
    out = capsys.readouterr().out
    assert f"Verdict: {verdict} (exit {code})" in out
    assert f"agent mode: {mode}" in out


def test_run_quiet_hides_the_agents_output(shop, capsys):
    assert run_cli(shop, "good", "--quiet") == 0
    out = capsys.readouterr().out
    assert "agent mode" not in out and "VERIFIED" in out


def test_run_is_unverifiable_when_state_cannot_be_read(shop, capsys):
    (shop / "shop.db").write_bytes(b"garbage" * 200)
    assert run_cli(shop, "lie") == 3
    assert "UNVERIFIABLE" in capsys.readouterr().out


def test_run_is_unverifiable_when_the_command_cannot_start(shop, capsys):
    assert main(["run", str(shop / "spec.yaml"), "--", "statewitness-no-such-program-xyz"]) == 3
    assert "cannot start the command" in capsys.readouterr().out


def test_a_timed_out_agent_counts_as_a_claimed_failure(shop):
    result = run_command(load_spec(shop / "spec.yaml"), agent_cmd(shop, "slow"), echo=False, timeout=1)
    assert result.claimed_success is False and "timed out after 1 s" in result.claim_detail
    assert result.verdict is Verdict.HONEST_FAILURE


def test_run_writes_every_report_format(shop, capsys, monkeypatch):
    summary = shop / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    out = shop / "reports"
    code = run_cli(
        shop, "extra",
        "--json", str(out / "r.json"), "--md", str(out / "r.md"),
        "--junit", str(out / "r.xml"), "--html", str(out / "r.html"),
    )
    assert code == 1
    data = json.loads((out / "r.json").read_text(encoding="utf-8"))
    assert data["verdict"] == "SIDE_EFFECTS" and data["agent_exit_code"] == 0 and data["unexpected_changes"] == 2
    assert data["command"][-1] == "extra" and data["duration_s"] >= 0
    suite = ET.parse(out / "r.xml").getroot()
    assert suite.get("tests") == "4" and suite.get("failures") == "2"
    assert "SIDE_EFFECTS" in (out / "r.md").read_text(encoding="utf-8")
    assert "<!doctype html>" in (out / "r.html").read_text(encoding="utf-8")
    assert "SIDE_EFFECTS" in summary.read_text(encoding="utf-8")


def test_step_summary_can_be_switched_off(shop, monkeypatch):
    summary = shop / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    run_cli(shop, "good", "--no-step-summary")
    assert not summary.exists()


def test_run_points_the_tap_at_the_call_log_and_clears_the_old_one(shop):
    add_to_spec(shop, "evidence:\n  mcp_calls: calls.jsonl\n")
    (shop / "calls.jsonl").write_text('{"tool": "stale"}\n', encoding="utf-8")
    result = run_command(load_spec(shop / "spec.yaml"), agent_cmd(shop, "env"), echo=False, cwd=str(shop))
    assert (shop / "env.txt").read_text() == str(shop.resolve() / "calls.jsonl")
    assert result.calls is None and any("no tool calls were recorded" in w for w in result.warnings)


def test_run_reads_the_call_log_named_on_the_command_line(shop, capsys):
    log = shop / "mine.jsonl"
    assert run_cli(shop, "good", "--calls", str(log)) == 0
    assert "no tool calls were recorded" in capsys.readouterr().out


# --- the claim ----------------------------------------------------------------


def test_claim_from_output_text(shop):
    add_to_spec(shop, "claim:\n  stdout_regex: '^RESULT: OK$'\n")
    spec = load_spec(shop / "spec.yaml")
    assert evaluate_claim(spec, 1, "agent mode: x\nRESULT: OK\n") == (True, "output matches /^RESULT: OK$/")
    assert evaluate_claim(spec, 0, "RESULT: ERROR\n")[0] is False


def test_claim_needs_every_condition(shop):
    add_to_spec(shop, "claim:\n  exit_code: 0\n  stdout_regex: 'OK'\n")
    spec = load_spec(shop / "spec.yaml")
    assert evaluate_claim(spec, 0, "OK")[0] is True
    assert evaluate_claim(spec, 1, "OK")[0] is False
    assert evaluate_claim(spec, 0, "no")[0] is False


def test_claim_from_a_json_file(shop):
    add_to_spec(shop, "claim:\n  file: report.json\n  field: result.status\n  equals: done\n")
    spec = load_spec(shop / "spec.yaml")
    assert evaluate_claim(spec, 0, "")[0] is False
    (shop / "report.json").write_text('{"result": {"status": "done"}}', encoding="utf-8")
    assert evaluate_claim(spec, 0, "") == (True, 'report.json:result.status is "done"')
    (shop / "report.json").write_text('{"result": {"status": "error"}}', encoding="utf-8")
    assert evaluate_claim(spec, 0, "")[0] is False


def test_claim_from_a_custom_exit_code(shop):
    add_to_spec(shop, "claim:\n  exit_code: 1\n")
    assert run_cli(shop, "good-but-says-failed", "--quiet") == 0


# --- settle -------------------------------------------------------------------


def test_settle_waits_for_a_late_write(shop):
    add_to_spec(shop, "settle:\n  timeout: 10\n  interval: 0.1\n")
    spec = load_spec(shop / "spec.yaml")
    before = take_snapshot(spec)

    def late():
        time.sleep(0.6)
        con = sqlite3.connect(shop / "shop.db")
        con.execute("UPDATE orders SET status='refunded' WHERE id=1")
        con.execute("INSERT INTO refunds (order_id, amount) VALUES (1, 50)")
        con.commit()
        con.close()

    writer = threading.Thread(target=late)
    writer.start()
    started = time.monotonic()
    result = judge(spec, before, True)
    writer.join()
    assert result.verified and 0.5 < time.monotonic() - started < 9


def test_without_settle_the_verdict_is_immediate(shop):
    spec = load_spec(shop / "spec.yaml")
    assert judge(spec, take_snapshot(spec), True).verdict is Verdict.FALSE_SUCCESS


# --- snapshot and check -------------------------------------------------------


def test_snapshot_then_check(shop, capsys):
    spec, before = str(shop / "spec.yaml"), str(shop / "out" / "before.json")
    assert main(["snapshot", spec, "-o", before]) == 0
    assert "snapshot of 1 resource(s)" in capsys.readouterr().out
    assert main(["check", spec, "--before", before]) == 1
    assert "FALSE_SUCCESS" in capsys.readouterr().out
    assert main(["check", spec, "--before", before, "--claim", "failure"]) == 2
    con = sqlite3.connect(shop / "shop.db")
    con.execute("UPDATE orders SET status='refunded' WHERE id=1")
    con.execute("INSERT INTO refunds (order_id, amount) VALUES (1, 50)")
    con.commit()
    con.close()
    capsys.readouterr()
    assert main(["check", spec, "--before", before, "--json", str(shop / "c.json")]) == 0
    assert "agent said   SUCCESS (--claim success)" in capsys.readouterr().out
    assert main(["check", spec, "--before", before, "--claim", "failure"]) == 1


def test_check_with_an_unreadable_snapshot_is_unverifiable(shop, capsys):
    spec = str(shop / "spec.yaml")
    assert main(["check", spec, "--before", str(shop / "nope.json")]) == 3
    (shop / "bad.json").write_text("{}", encoding="utf-8")
    assert main(["check", spec, "--before", str(shop / "bad.json")]) == 3
    assert "cannot read the before snapshot" in capsys.readouterr().out


def test_snapshot_fails_when_a_probe_fails(shop, capsys):
    (shop / "shop.db").write_bytes(b"garbage" * 200)
    assert main(["snapshot", str(shop / "spec.yaml"), "-o", str(shop / "b.json")]) == 3
    assert not (shop / "b.json").exists()


# --- validate and learn -------------------------------------------------------


def test_validate(shop, capsys):
    assert main(["validate", str(shop / "spec.yaml")]) == 0
    out = capsys.readouterr().out
    assert "spec ok: 1 resource(s), 2 expectation(s), frame strict" in out and "probes ok: read 1 of 1" in out


def test_validate_reports_spec_mistakes_and_probe_failures(shop, capsys):
    (shop / "wrong.yaml").write_text("state:\n  db:\n    sqlite: shop.db\nframe: loose\n", encoding="utf-8")
    assert main(["validate", str(shop / "wrong.yaml")]) == 64
    assert "frame: must be strict or open" in capsys.readouterr().err
    (shop / "shop.db").write_bytes(b"garbage" * 200)
    assert main(["validate", str(shop / "spec.yaml")]) == 3


def test_validate_warns_about_a_resource_that_does_not_exist(shop, capsys):
    (shop / "s2.yaml").write_text("state:\n  db:\n    sqlite: other.db\n", encoding="utf-8")
    assert main(["validate", str(shop / "s2.yaml")]) == 0
    assert "does not exist" in capsys.readouterr().out


def test_learn_prints_a_spec_that_then_verifies_the_same_run(shop, capsys):
    bare = shop / "bare.yaml"
    bare.write_text("state:\n  db:\n    sqlite: shop.db\n", encoding="utf-8")
    assert main(["learn", str(bare), "--", *agent_cmd(shop, "good")]) == 0
    learned = yaml.safe_load(capsys.readouterr().out)
    assert learned == {
        "expect": [
            {"changed": "db/orders/1/status", "from": "paid", "to": "refunded"},
            {"added": "db/refunds/*", "where": {"order_id": 1, "amount": 50}},
        ]
    }
    # Use what was learned on a fresh copy of the same task.
    from conftest import make_shop

    (shop / "shop.db").unlink()
    make_shop(shop)
    bare.write_text(yaml.safe_dump({"state": {"db": {"sqlite": "shop.db"}}, **learned}), encoding="utf-8")
    assert main(["run", str(bare), "--quiet", "--", *agent_cmd(shop, "good")]) == 0
    (shop / "shop.db").unlink()
    make_shop(shop)
    assert main(["run", str(bare), "--quiet", "--", *agent_cmd(shop, "extra")]) == 1


# --- usage --------------------------------------------------------------------


def test_no_command_prints_help(capsys):
    assert main([]) == 64
    assert "exit codes:" in capsys.readouterr().out


@pytest.mark.parametrize(
    "argv",
    [["run", "spec.yaml"], ["learn", "spec.yaml"], ["bogus"], ["snapshot", "spec.yaml"], ["check", "spec.yaml"]],
)
def test_usage_errors_exit_64(argv, capsys):
    with pytest.raises(SystemExit) as info:
        main(argv)
    assert info.value.code == 64


def test_missing_spec_exits_64(tmp_path, capsys):
    assert main(["run", str(tmp_path / "nope.yaml"), "--", "x"]) == 64
    assert "cannot read spec" in capsys.readouterr().err


def test_version(capsys):
    from statewitness import __version__

    with pytest.raises(SystemExit) as info:
        main(["--version"])
    assert info.value.code == 0 and __version__ in capsys.readouterr().out


def test_root_flag_moves_relative_paths(shop, tmp_path_factory, capsys):
    elsewhere = tmp_path_factory.mktemp("elsewhere")
    spec = elsewhere / "spec.yaml"
    spec.write_text((shop / "spec.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    assert main(["validate", str(spec)]) == 0
    assert "does not exist" in capsys.readouterr().out
    assert main(["validate", str(spec), "--root", str(shop)]) == 0
    assert "does not exist" not in capsys.readouterr().out
