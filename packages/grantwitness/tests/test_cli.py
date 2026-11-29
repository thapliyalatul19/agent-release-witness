# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
import json
import subprocess
import sys

import pytest
import yaml

from grantwitness import __version__
from grantwitness.cli import main

from conftest import SHOP, jsonl, tool

TOOLS = [tool("get_order", readOnlyHint=True), tool("refund_order", destructiveHint=False), tool("delete_customer", destructiveHint=True)]


def log_records(n=20, catalog=True, extra=()):
    rows = [{"kind": "catalog", "tools": TOOLS}] if catalog else []
    rows += [{"ts": f"2026-01-01T00:00:{i:02d}+00:00", "tool": "get_order", "arguments": {"order_id": i}, "ok": True} for i in range(n)]
    return jsonl(*rows, *extra)


@pytest.fixture(autouse=True)
def no_step_summary(monkeypatch):
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)


def test_fail_exit_and_text(write, capsys):
    assert main(["audit", str(write("run.jsonl", log_records()))]) == 1
    out = capsys.readouterr().out
    assert "result   FAIL  1 high, 1 medium, 0 low" in out and "UNUSED_GRANT  delete_customer" in out
    assert "\x1b[" not in out


def test_pass_exit(write, capsys):
    extra = [{"tool": "refund_order", "arguments": {}}, {"tool": "delete_customer", "arguments": {}}]
    assert main(["audit", str(write("run.jsonl", log_records(extra=extra)))]) == 0
    assert "result   PASS" in capsys.readouterr().out


def test_inconclusive_exit(write, capsys):
    assert main(["audit", str(write("run.jsonl", log_records(n=0)))]) == 2
    assert "INCONCLUSIVE" in capsys.readouterr().out


def test_strict_changes_the_exit_code(write, capsys):
    policy = write("p.yaml", "accept_unused: [delete_customer]\n")
    log = str(write("run.jsonl", log_records()))
    assert main(["audit", log, "--policy", str(policy)]) == 0
    assert main(["audit", log, "--policy", str(policy), "--strict"]) == 1


def test_all_report_files_and_the_suggestion(write, tmp_path, capsys):
    log = write("run.jsonl", log_records())
    out = tmp_path / "out" / "nested"
    args = ["audit", str(log), "--agent", "bot", "--json", str(out / "r.json"), "--md", str(out / "r.md")]
    args += ["--html", str(out / "r.html"), "--suggest", str(out / "allow.yaml")]
    assert main(args) == 1
    data = json.loads((out / "r.json").read_text(encoding="utf-8"))
    assert data["agent"] == "bot" and data["catalog_source"] == "the call logs"
    assert (out / "r.md").read_text(encoding="utf-8").startswith("## GrantWitness: bot")
    assert "<title>GrantWitness: FAIL - bot</title>" in (out / "r.html").read_text(encoding="utf-8")
    assert yaml.safe_load((out / "allow.yaml").read_text(encoding="utf-8"))["grant"] == ["get_order"]
    assert b"\r\n" not in (out / "allow.yaml").read_bytes()


def test_catalog_file_overrides_the_log(write, capsys):
    log = write("run.jsonl", log_records())
    cat = write("catalog.json", {"tools": [tool("get_order", readOnlyHint=True)]})
    assert main(["audit", str(log), "--catalog", str(cat)]) == 0
    assert "server offers 1" in capsys.readouterr().out


def test_statewitness_log_needs_a_catalog_or_an_allowlist(write, capsys):
    log = str(write("sw.jsonl", log_records(catalog=False)))
    assert main(["audit", log]) == 64
    assert "nothing to compare the calls against" in capsys.readouterr().err
    assert main(["audit", log, "--catalog", str(write("c.json", {"tools": TOOLS}))]) == 1
    assert main(["audit", log, "--policy", str(write("p.yaml", "grant: [get_order]\n"))]) == 0


def test_policy_limit_and_redact(write, capsys):
    policy = write("p.yaml", "grant: [get_order, refund_order, delete_customer]\nlimits:\n  get_order:\n    order_id: {max: 18}\n")
    log = str(write("run.jsonl", log_records()))
    assert main(["audit", log, "--policy", str(policy)]) == 1
    assert "order_id=19" in capsys.readouterr().out
    assert main(["audit", log, "--policy", str(policy), "--redact"]) == 1
    out = capsys.readouterr().out
    assert "order_id=<int>" in out and "order_id=19" not in out


def test_notes_for_mixed_logs(write, capsys):
    one = write("one.jsonl", log_records())
    two = write("two.jsonl", jsonl({"kind": "catalog", "tools": TOOLS[:1]}, {"tool": "get_order"}, "junk"))
    three = write("three.jsonl", jsonl({"tool": "get_order"}))
    main(["audit", str(one), str(two), str(three)])
    out = capsys.readouterr().out
    assert "1 record(s) in two.jsonl could not be read" in out
    assert "The tool list differs between logs" in out
    assert "1 log(s) carry no tool list" in out and "across 3 log(s)" in out


def test_a_folder_or_a_wildcard_stands_for_its_logs(write, tmp_path, capsys):
    write("run-1.jsonl", log_records())
    write("run-2.jsonl", log_records(catalog=False))
    write("notes.txt", "not a log")
    assert main(["audit", str(tmp_path)]) == 1
    assert "40 call(s) across 2 log(s)" in capsys.readouterr().out
    assert main(["audit", str(tmp_path / "run-*.jsonl")]) == 1
    assert "40 call(s) across 2 log(s)" in capsys.readouterr().out
    assert main(["audit", str(tmp_path / "nothing-*.jsonl")]) == 64
    assert "no call log matches" in capsys.readouterr().err
    empty = tmp_path / "empty"
    empty.mkdir()
    assert main(["audit", str(empty)]) == 64
    assert "no .jsonl, .ndjson or .json file" in capsys.readouterr().err


def test_github_step_summary(write, tmp_path, monkeypatch, capsys):
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    log = str(write("run.jsonl", log_records()))
    main(["audit", log, "--no-step-summary"])
    assert not summary.exists()
    main(["audit", log])
    assert "## GrantWitness: agent" in summary.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "make_args, message",
    [
        (lambda w: ["audit", "missing.jsonl"], "call log not found"),
        (lambda w: ["audit", str(w("l.jsonl", log_records())), "--policy", "missing.yaml"], "policy file not found"),
        (lambda w: ["audit", str(w("l.jsonl", log_records())), "--catalog", "missing.json"], "catalog file not found"),
        (lambda w: ["audit", str(w("l.jsonl", log_records())), "--policy", str(w("p.yaml", "oops: 1\n"))], "unknown key"),
        (lambda w: ["audit", str(w("c.json", {"tools": TOOLS}))], "--catalog"),
    ],
)
def test_input_errors_exit_64(make_args, message, write, capsys):
    assert main(make_args(write)) == 64
    assert message in capsys.readouterr().err


def test_usage_errors_exit_64(capsys):
    assert main([]) == 64
    for argv in (["audit"], ["nonsense"], ["snapshot", "-o", "x.json"], ["tap"]):
        with pytest.raises(SystemExit) as exc:
            main(argv)
        assert exc.value.code == 64


def test_version(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0 and capsys.readouterr().out.strip() == f"grantwitness {__version__}"


def test_snapshot_command_then_audit_with_it(write, tmp_path, capsys):
    out = tmp_path / "catalog.json"
    assert main(["snapshot", "-o", str(out), "--"] + SHOP) == 0
    assert "saved 6 tool(s)" in capsys.readouterr().out
    assert len(json.loads(out.read_text(encoding="utf-8"))["tools"]) == 6
    log = write("sw.jsonl", jsonl(*[{"tool": "get_order", "arguments": {}} for _ in range(20)]))
    assert main(["audit", str(log), "--catalog", str(out)]) == 1
    assert "catalog" not in capsys.readouterr().err


def test_snapshot_of_a_broken_server(tmp_path, capsys):
    assert main(["snapshot", "-o", str(tmp_path / "c.json"), "--", sys.executable, "-c", "pass"]) == 64
    assert "grantwitness snapshot:" in capsys.readouterr().err
    assert not (tmp_path / "c.json").exists()


def test_module_entry_point_and_real_exit_code(write):
    log = write("run.jsonl", log_records())
    done = subprocess.run([sys.executable, "-m", "grantwitness", "audit", str(log), "--no-color"], capture_output=True, text=True)
    assert done.returncode == 1 and "GrantWitness: agent" in done.stdout


def test_tap_reports_a_server_that_cannot_start(tmp_path):
    done = subprocess.run(
        [sys.executable, "-m", "grantwitness", "tap", "--log", str(tmp_path / "l.jsonl"), "--", str(tmp_path / "nope")],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
    )
    assert done.returncode == 127 and "cannot start server" in done.stderr
