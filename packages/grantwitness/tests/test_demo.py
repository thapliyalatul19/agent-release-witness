# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
import json

import pytest
import yaml

from grantwitness import load_policy
from grantwitness.cli import main
from grantwitness.demo import EXPECTED, HERE, run_demo
from grantwitness.demo.refund_agent import TASKS, run_task
from grantwitness.logs import read_logs


@pytest.fixture(scope="module")
def demo(tmp_path_factory):
    out = tmp_path_factory.mktemp("demo") / "grantwitness-demo"
    lines = []
    code = run_demo(str(out), echo=lines.append)
    return out, code, "\n".join(lines)


def report(out, name):
    return json.loads((out / f"{name}.json").read_text(encoding="utf-8"))


def found(data):
    return sorted((f["code"], f["tool"], f["severity"]) for f in data["findings"])


def test_demo_gives_the_expected_exit_codes(demo):
    out, code, text = demo
    assert code == 0
    assert [report(out, name)["exit_code"] for name, _ in EXPECTED] == [want for _, want in EXPECTED] == [1, 1, 0]
    assert "The demo did not give the expected exit codes" not in text


def test_audit_1_no_allowlist(demo):
    data = report(demo[0], "1-no-allowlist")
    assert found(data) == [
        ("UNUSED_GRANT", "delete_customer", "high"),
        ("UNUSED_GRANT", "export_all_orders", "low"),
        ("UNUSED_GRANT", "list_orders", "low"),
    ]
    assert data["summary"]["held"] == 6 and data["summary"]["used"] == 3 and data["summary"]["calls"] == 6
    assert data["has_allowlist"] is False


def test_audit_2_team_allowlist(demo):
    data = report(demo[0], "2-team-allowlist")
    assert found(data) == [
        ("EXPOSED_UNGRANTED", "delete_customer", "medium"),
        ("EXPOSED_UNGRANTED", "export_all_orders", "medium"),
        ("LIMIT_EXCEEDED", "refund_order", "high"),
        ("STALE_GRANT", "issue_store_credit", "low"),
        ("UNGRANTED_CALL", "send_email", "high"),
        ("UNUSED_GRANT", "list_orders", "low"),
    ]
    limit = next(f for f in data["findings"] if f["code"] == "LIMIT_EXCEEDED")
    assert limit["detail"] == ["run-4.jsonl:5  amount_cents=12000"]  # the real file line: the demo logs are new-format


def test_audit_3_suggested_allowlist_is_clean(demo):
    data = report(demo[0], "3-suggested-allowlist")
    assert data["findings"] == [] and data["verdict"] == "PASS"
    assert data["summary"]["offered"] == 3 and data["summary"]["held"] == 3


def test_suggested_policy_is_what_audit_3_used(demo):
    policy = load_policy(demo[0] / "suggested-policy.yaml")
    assert policy.agent == "refund-agent" and policy.grant == ["get_order", "refund_order", "send_email"]


def test_demo_writes_every_file(demo):
    out = demo[0]
    for name, _ in EXPECTED:
        for ext in ("json", "md", "html"):
            assert (out / f"{name}.{ext}").stat().st_size > 200
    assert (out / "team-policy.yaml").read_bytes() == (HERE / "team-policy.yaml").read_bytes()
    assert sorted(p.name for p in (out / "logs-2").iterdir()) == [f"run-{n}.jsonl" for n in (1, 2, 3, 4)]


def test_demo_logs_are_real_recordings(demo):
    data = read_logs(sorted((demo[0] / "logs-2").iterdir()))
    assert len(data.catalog) == 6 and len(data.calls) == 8 and all(c.ok for c in data.calls)
    assert all(c.ts for c in data.calls)


def test_demo_output_names_each_step(demo):
    text = demo[2]
    for needle in ("== 1. No allowlist", "== 2. The team's allowlist", "== 3. Adopt the suggested allowlist", "== Summary =="):
        assert needle in text
    assert "tool refund_order(order_id=1002, amount_cents=12000) -> ok" in text


def test_demo_can_run_twice_into_the_same_folder(tmp_path):
    out = tmp_path / "d"
    assert run_demo(str(out), echo=lambda _: None) == 0
    (out / "stale.txt").write_text("old", encoding="utf-8")
    assert run_demo(str(out), echo=lambda _: None) == 0
    assert not (out / "stale.txt").exists()


def test_demo_command(tmp_path, capsys):
    assert main(["demo", "--dir", str(tmp_path / "cli-demo"), "--no-color"]) == 0
    out = capsys.readouterr().out
    assert "3-suggested-allowlist    PASS" in out and "\x1b[" not in out


def test_bundled_team_policy_is_valid():
    policy = load_policy(HERE / "team-policy.yaml")
    assert policy.grant == ["get_order", "list_orders", "refund_order", "issue_store_credit"]
    assert yaml.safe_load((HERE / "team-policy.yaml").read_text(encoding="utf-8"))["risk"] == {"export_all_orders": "high"}


def test_agent_fails_cleanly_on_a_missing_order(tmp_path):
    lines = []
    assert run_task("refund", 4040, tmp_path / "l.jsonl", echo=lines.append) == 1
    assert "FAILED: could not read order 4040" in lines[-1]
    assert TASKS == ("refund", "refund-email", "lookup", "goodwill")


def test_agent_fails_cleanly_when_the_refund_tool_is_not_offered(tmp_path):
    lines = []
    with pytest.raises(Exception, match="Unknown tool"):
        run_task("refund", 1001, tmp_path / "l.jsonl", only="get_order", echo=lines.append)
    calls = read_logs([tmp_path / "l.jsonl"]).calls
    assert [(c.tool, c.ok) for c in calls] == [("get_order", True), ("refund_order", False)]
