# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""The streaming read behind the claim check: final answer, shell steps and file writes, from synthetic transcripts."""
import json

from agent_release_witness.traces.claim_scan import run_groups, scan_claude_file, scan_codex_file, scan_run_file, sniff_agent


def _line(kind, message, ts, **extra):
    rec = {"type": kind, "message": message, "timestamp": ts, "sessionId": "synthetic-session", "isSidechain": False}
    rec.update(extra)
    return json.dumps(rec, separators=(",", ":"))


def _claude(tmp_path, name="s.jsonl", final="all done", with_tail_tool=False):
    lines = [
        _line("user", {"role": "user", "content": "go"}, "2026-03-10T00:00:01.000Z"),
        _line("assistant", {"id": "m1", "role": "assistant", "model": "x", "content": [
            {"type": "text", "text": "starting"},
            {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "pytest -q"}}]}, "2026-03-10T00:00:02.000Z"),
        _line("user", {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "Exit code 1\n2 failed",
                                                     "is_error": True}]}, "2026-03-10T00:00:03.000Z"),
        _line("assistant", {"id": "m2", "role": "assistant", "model": "x", "content": [
            {"type": "tool_use", "id": "t2", "name": "Write", "input": {"file_path": "/p/a.py", "content": "x"}}]}, "2026-03-10T00:00:04.000Z"),
        _line("user", {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t2", "content": "ok"}]}, "2026-03-10T00:00:05.000Z"),
        _line("assistant", {"id": "m3", "role": "assistant", "model": "x", "content": [{"type": "text", "text": final}]}, "2026-03-10T00:00:06.000Z"),
    ]
    if with_tail_tool:
        lines.append(_line("assistant", {"id": "m4", "role": "assistant", "model": "x", "content": [
            {"type": "tool_use", "id": "t3", "name": "Bash", "input": {"command": "ls"}}]}, "2026-03-10T00:00:07.000Z"))
    path = tmp_path / name
    path.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))
    return path


def test_claude_file_gives_final_text_steps_and_exit_codes(tmp_path):
    scan = scan_claude_file(_claude(tmp_path))
    assert scan.final_text == "all done" and scan.final_line == 6 and not scan.ended_on_tool
    shell, write = scan.steps
    assert (shell.kind, shell.exit_code, shell.is_error, shell.line, shell.result_line) == ("shell", 1, True, 2, 3)
    assert shell.head.startswith("Exit code 1")
    assert (write.kind, write.text, write.is_error, write.exit_code) == ("write", "/p/a.py", False, 0)
    assert scan.first_ns is not None and scan.session_id == "synthetic-session"


def test_a_transcript_ending_on_a_tool_call_has_no_final_answer(tmp_path):
    scan = scan_claude_file(_claude(tmp_path, with_tail_tool=True))
    assert scan.final_text is None and scan.ended_on_tool


def test_spaced_json_and_damaged_lines_are_read(tmp_path):
    path = _claude(tmp_path)
    spaced = [json.dumps(json.loads(l)) for l in path.read_text(encoding="utf-8").splitlines()]
    path.write_text("\n".join(spaced[:3] + ['{"tool_use": broken'] + spaced[3:]) + "\n", encoding="utf-8")
    scan = scan_claude_file(path)
    assert scan.final_text == "all done" and len(scan.steps) == 2 and scan.unreadable_lines == 1


def test_codex_rollout_is_sniffed_and_read(tmp_path):
    lines = [
        {"timestamp": "2026-03-10T00:00:01.000Z", "type": "session_meta", "payload": {"id": "c1", "cli_version": "0.169.0"}},
        {"timestamp": "2026-03-10T00:00:02.000Z", "type": "event_msg", "payload": {"type": "item_completed", "item": {
            "type": "CommandExecution", "command": ["pwsh.exe", "-Command", "pytest -q"], "status": "failed", "exit_code": 2,
            "aggregated_output": "boom"}}},
        {"timestamp": "2026-03-10T00:00:03.000Z", "type": "event_msg", "payload": {"type": "task_complete", "last_agent_message": "finished"}},
    ]
    path = tmp_path / "rollout-x.jsonl"
    path.write_text("\n".join(json.dumps(l, separators=(",", ":")) for l in lines) + "\n", encoding="utf-8")
    assert sniff_agent(path) == "codex"
    scan = scan_run_file(path)
    assert scan.agent == "codex" and scan.final_text == "finished" and scan.session_id == "c1"
    step = scan.steps[0]
    assert (step.text, step.exit_code, step.is_error) == ("pytest -q", 2, True)
    assert scan_codex_file(path, with_steps=False).steps == []


def test_groups_put_a_session_with_its_subagents_and_keep_orphans_apart(tmp_path):
    main = _claude(tmp_path, "p1.jsonl")
    (tmp_path / "p1" / "subagents").mkdir(parents=True)
    _claude(tmp_path / "p1" / "subagents", "agent-a.jsonl")
    lone = tmp_path / "gone" / "subagents"
    lone.mkdir(parents=True)
    _claude(lone, "agent-b.jsonl")
    groups = [[p.name for p in g] for g in run_groups([tmp_path])]
    assert ["p1.jsonl", "agent-a.jsonl"] in groups and ["agent-b.jsonl"] in groups and len(groups) == 2
    assert [[p.name for p in g] for g in run_groups([main], include_subagents=False)] == [["p1.jsonl"]]
