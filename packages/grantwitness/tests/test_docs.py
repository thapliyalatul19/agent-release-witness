# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""The README and the policy reference must match what the tool really does."""
import re
from pathlib import Path

import pytest
import yaml

from grantwitness import audit, load_policy, read_logs
from grantwitness.audit import CODES, suggest_policy
from grantwitness.cli import build_parser
from grantwitness.demo import run_demo
from grantwitness.policy import KEYS, RULES, build_policy
from grantwitness.report import to_text

ROOT = Path(__file__).resolve().parents[1]
README = (ROOT / "README.md").read_text(encoding="utf-8")
REFERENCE = (ROOT / "docs" / "policy-reference.md").read_text(encoding="utf-8")


def blocks(text, language):
    return re.findall(rf"```{language}\n(.*?)```", text, flags=re.S)


@pytest.fixture(scope="module")
def demo(tmp_path_factory):
    out = tmp_path_factory.mktemp("docs") / "demo"
    assert run_demo(str(out), echo=lambda _: None) == 0
    return out


def test_readme_audit_output_is_the_real_output(demo):
    logs = sorted((demo / "logs-2").iterdir())
    data = read_logs(logs)
    report = audit(
        data.catalog,
        data.calls,
        load_policy(demo / "team-policy.yaml"),
        agent="refund-agent",
        catalog_source="the call logs",
        logs=len(logs),
    )
    assert blocks(README, "text")[0] == to_text(report)


def test_readme_suggested_allowlist_is_the_real_file(demo):
    suggested = (demo / "suggested-policy.yaml").read_text(encoding="utf-8")
    assert suggested in blocks(README, "yaml")
    assert suggested == suggest_policy(
        audit(read_logs(sorted((demo / "logs-1").iterdir())).catalog, read_logs(sorted((demo / "logs-1").iterdir())).calls, agent="refund-agent", logs=3)
    )


def test_every_policy_example_is_a_valid_policy():
    examples = [b for b in blocks(README, "yaml") + blocks(REFERENCE, "yaml") if "grant" in b and "run:" not in b]
    assert len(examples) >= 3
    for example in examples:
        build_policy(yaml.safe_load(example))


def test_reference_example_rules_behave_as_described():
    policy = build_policy(yaml.safe_load(blocks(REFERENCE, "yaml")[0]))
    assert [b.rule for b in policy.check("refund_order", {"amount_cents": 10001, "reason": "x" * 201})] == ["max", "max_length"]
    assert policy.check("send_email", {"to": "ada@example.com"}) == []
    assert [b.rule for b in policy.check("send_email", {"to": "ada@evil.test"})] == ["pattern"]
    assert [b.rule for b in policy.check("deploy", {"target": {"env": "prod"}})] == ["one_of"]
    assert [b.rule for b in policy.check("run_sql", {"query": "DROP TABLE x", "admin_override": False})] == [
        "not_pattern",
        "forbidden",
    ]
    assert policy.check("run_sql", {"query": "select 1"}) == []
    assert policy.granted("report_weekly") and policy.accepts_unused("refund_order")


def test_docs_name_every_code_key_and_rule():
    for code in CODES:
        assert f"`{code}`" in README
    for key in KEYS:
        assert f"## `{key}`" in REFERENCE
    for rule in RULES:
        assert f"| `{rule}:" in REFERENCE


def test_every_command_and_flag_in_the_readme_exists():
    parser = build_parser()
    commands = parser._subparsers._group_actions[0].choices
    for name in re.findall(r"(?<!from )grantwitness (\w+)", README + REFERENCE):
        assert name in commands, name
    known = {opt for sub in commands.values() for action in sub._actions for opt in action.option_strings}
    for flag in set(re.findall(r"`(--[a-z-]+)", README)):
        assert flag in known, flag


def test_readme_python_example_runs(demo, monkeypatch, capsys):
    logs = demo / "logs"
    logs.mkdir()
    for n in (1, 2):
        (logs / f"run-{n}.jsonl").write_bytes((demo / "logs-2" / f"run-{n}.jsonl").read_bytes())
    (demo / "policy.yaml").write_bytes((demo / "team-policy.yaml").read_bytes())
    monkeypatch.chdir(demo)
    exec(blocks(README, "python")[0], {})
    assert capsys.readouterr().out.startswith("FAIL [('UNGRANTED_CALL', 'send_email')")


def test_readme_client_config_is_valid_json_and_a_real_command():
    import json

    config = json.loads(blocks(README, "json")[0])
    server = config["mcpServers"]["shop"]
    args = build_parser().parse_args(server["args"])
    assert server["command"] == "grantwitness" and args.cmd == "tap" and args.server[0] == "--"


def test_no_private_details_in_the_shipped_files():
    names = ["README.md", "docs/policy-reference.md"]
    shared = [ROOT.parent.parent / n for n in ("CITATION.cff", "NOTICE", "pyproject.toml", "CHANGELOG.md")]  # one copy for the whole repository
    files = [ROOT / n for n in names] + shared + sorted((ROOT / "src").rglob("*.py")) + sorted((ROOT / "src").rglob("*.yaml"))
    for path in files:
        text = path.read_text(encoding="utf-8")
        for needle in ("C:\\", "/Users/", "/home/", "@gmail", "TODO", "FIXME"):
            assert needle not in text, f"{needle} in {path.name}"
