# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""``grant audit`` over Claude Code session transcripts, on synthetic sessions."""
import json

import pytest

from grantwitness.cli import main
from grantwitness.sessions import BUILTIN, build_session_audit, split_tool
from session_synth import SECRET, Session, build_estate


@pytest.fixture()
def estate(tmp_path):
    paths = build_estate(tmp_path / "in")
    return tmp_path, paths


def server(audit, name):
    return next(s for s in audit["servers"] if s["server"] == name)


def test_split_tool():
    assert split_tool("mcp__srv__do_it") == ("srv", "do_it")
    assert split_tool("mcp__srv__a__b") == ("srv", "a__b")
    assert split_tool("Bash") == (BUILTIN, "Bash")


def test_each_session_is_judged_on_what_it_held(estate):
    root, _ = estate
    audit = build_session_audit([root / "in"])
    s = audit["sessions"]
    assert (s["total"], s["with_tool_list"], s["tool_list_missing"]) == (3, 2, 1)
    rows = {r["entrypoint"]: r for r in s["by_entrypoint"]}
    # the headless worker held 2 tools and is judged against 2, not against the 7 the interactive session held
    assert rows["sdk-cli"]["tools_held_max"] == 2
    assert rows["claude-vscode"]["tools_held_max"] == 7
    assert rows["sdk-cli"]["held_and_unused_median"] == 1  # Read was held and never called by the worker
    assert rows["sdk-cli"]["sessions_with_tool_list"] == 1  # the session without a list is not judged


def test_server_rollup_and_zero_call_flag(estate):
    root, _ = estate
    audit = build_session_audit([root / "in"])
    one, two = server(audit, "srvone"), server(audit, "srvtwo")
    assert (one["tools_offered"], one["tools_used"], one["sessions_holding"], one["sessions_calling"]) == (2, 1, 1, 1)
    assert not one["zero_calls_whole_server"]
    # srvtwo's tool was called by the sub-agent, which is attributed to the parent session
    assert (two["tools_offered"], two["tools_used"], two["sessions_calling"]) == (2, 1, 1)
    est = audit["estate_union_for_comparison"]
    assert (est["mcp_servers"], est["mcp_tool_names_offered"], est["mcp_tool_names_called"]) == (2, 4, 2)
    assert est["servers_with_zero_calls"] == 0
    assert "NOT a per-session finding" in est["note"]


def test_whole_server_zero_calls_and_share_with_no_mcp_call(tmp_path):
    for i, entry in enumerate(("sdk-cli", "sdk-cli", "claude-vscode")):
        s = Session(f"sess-{i}", entry=entry)
        s.shape(["Bash"])
        s.deferred_delta(["mcp__quiet__a", "mcp__quiet__b", "mcp__busy__x"])
        s.call([("c", "Bash" if i else "mcp__busy__x", {})])
        s.result("c", None)
        s.write(tmp_path / "p" / f"sess-{i}.jsonl")
    audit = build_session_audit([tmp_path])
    assert server(audit, "quiet")["zero_calls_whole_server"] is True
    assert server(audit, "busy")["zero_calls_whole_server"] is False
    ses = audit["sessions"]
    assert (ses["holding_mcp_tools"], ses["held_mcp_tools_called_none_of_them"]) == (3, 2)
    assert ses["called_no_mcp_tool"] == 2
    assert audit["estate_union_for_comparison"]["servers_with_zero_calls"] == 1
    assert audit["estate_union_for_comparison"]["tool_names_on_zero_call_servers"] == 2


def test_a_called_tool_that_was_never_offered_is_not_counted_as_used(tmp_path):
    s = Session("sess-x")
    s.shape(["Bash"])
    s.deferred_delta(["mcp__srv__a"])
    s.call([("c", "mcp__srv__typo", {})])
    s.result("c", None)
    s.write(tmp_path / "p" / "sess-x.jsonl")
    audit = build_session_audit([tmp_path])
    est = audit["estate_union_for_comparison"]
    assert (est["mcp_tool_names_called"], est["mcp_tool_names_called_but_never_offered"]) == (0, 1)
    assert audit["sessions"]["held_mcp_tools_called_none_of_them"] == 1


def test_context_cost_is_estimated_with_a_stated_rule_and_unknown_is_not_zero(estate):
    root, _ = estate
    audit = build_session_audit([root / "in"])
    c = audit["held_and_unused_context"]
    assert "characters / 4" in c["estimate_rule"]
    assert c["held_unused_tool_slots_with_known_size"] > 0
    assert server(audit, "srvone")["context_tokens_per_holding_session_median"] is not None
    s = Session("sess-n")
    s.deferred_delta(["mcp__srv__a"])
    # no listing size recorded: strip the addedLines
    lines = [json.loads(line) for line in s.lines]
    for rec in lines:
        rec["attachment"].pop("addedLines")
    s.lines = [json.dumps(rec) for rec in lines]
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        s.write(Path(tmp) / "p" / "sess-n.jsonl")
        audit = build_session_audit([tmp])
    assert audit["held_and_unused_context"]["held_unused_tool_slots_size_unknown"] == 1
    assert server(audit, "srv")["context_tokens_per_holding_session_median"] is None


def test_window_project_and_subagent_options(estate):
    root, _ = estate
    day = build_session_audit([root / "in"], since="2026-03-11", until="2026-03-11")
    assert day["sessions"]["total"] == 1
    worker = build_session_audit([root / "in"], projects=["worker"])
    assert worker["sessions"]["total"] == 2
    nosub = build_session_audit([root / "in"], include_subagents=False)
    assert server(nosub, "srvtwo")["tools_used"] == 0
    assert nosub["files"]["subagent"] == 0


def test_cli_detects_transcripts_and_writes_every_format(estate, capsys):
    root, _ = estate
    out = root / "out"
    code = main(["audit", str(root / "in"), "--json", str(out / "a.json"), "--md", str(out / "a.md"), "--html", str(out / "a.html"),
                 "--no-step-summary"])
    text = capsys.readouterr().out
    assert code == 0
    assert "MCP servers: tools offered, tools used" in text
    assert "srvone" in text and "Per-tool detail, grouped by server" in text
    assert json.loads((out / "a.json").read_text(encoding="utf-8"))["sessions"]["total"] == 3
    assert "| server |" in (out / "a.md").read_text(encoding="utf-8")
    assert "<table>" in (out / "a.html").read_text(encoding="utf-8")
    blob = text + "".join((out / n).read_text(encoding="utf-8") for n in ("a.json", "a.md", "a.html"))
    for private in (SECRET, "rm -rf", "something failed", "synthetic listing line"):
        assert private not in blob


def test_cli_single_file_brings_its_subagent_folder(estate, capsys):
    _, paths = estate
    assert main(["audit", str(paths["a"]), "--no-step-summary"]) == 0
    text = capsys.readouterr().out
    assert "(1 session file, 1 sub-agent file)" in text


def test_cli_exit_2_when_no_session_has_a_tool_list(tmp_path, capsys):
    s = Session("sess-q")
    s.call([("c", "Bash", {})])
    s.result("c", None)
    s.write(tmp_path / "p" / "sess-q.jsonl")
    assert main(["audit", str(tmp_path), "--no-step-summary"]) == 2
    assert "0 sessions carry a tool list" in capsys.readouterr().out


def test_cli_rejects_gate_options_and_transcript_options_on_call_logs(estate, capsys):
    root, _ = estate
    assert main(["audit", str(root / "in"), "--policy", "x.yaml"]) == 64
    assert "applies to call logs" in capsys.readouterr().err
    log = root / "calls.jsonl"
    log.write_text(json.dumps({"tool": "t", "arguments": {}, "ok": True}) + "\n", encoding="utf-8")
    assert main(["audit", str(log), "--since", "2026-01-01"]) == 64
    assert "apply to Claude Code transcripts" in capsys.readouterr().err
    assert main(["audit", str(log), "--no-step-summary"]) == 64  # a call log still goes the old way
    assert "nothing to compare the calls against" in capsys.readouterr().err


def test_cli_bad_date(estate, capsys):
    root, _ = estate
    assert main(["audit", str(root / "in"), "--since", "soon"]) == 64
    assert "Not a valid date" in capsys.readouterr().err


def test_readme_session_example_is_the_real_output(tmp_path, capsys):
    from pathlib import Path

    readme = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8").replace("\r\n", "\n")
    shown = [b.split("```")[0] for b in readme.split("```text\n")[1:]]
    example = [b for b in shown if b.startswith("MCP servers: tools offered, tools used")]
    assert len(example) == 1, "the session example in the README is missing"
    build_estate(tmp_path / "projects")
    assert main(["audit", str(tmp_path / "projects"), "--since", "2026-03-10", "--until", "2026-03-12", "--no-step-summary"]) == 0
    assert example[0].strip("\n") in capsys.readouterr().out
