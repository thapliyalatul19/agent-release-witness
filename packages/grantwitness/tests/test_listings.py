# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Skills and agent types held and never used, in ``grant audit`` over Claude Code sessions (synthetic)."""
import json

import pytest

from grantwitness.cli import main
from grantwitness.listings import LISTING_CHARS_PER_TOKEN, pack_of, tokens
from grantwitness.sessions import build_session_audit
from hook_synth import BLOCK_TEXT, SECRET, HookSession
from session_synth import HOOK_DECISION

SKILLS = ["alpha", "pack:beta", "gamma", "delta", "rare-crit"]
AGENTS = ["worker-demo", "Plan", "unused-demo", "refuse-demo", "few-demo"]


def listed_session(sid, entry, tmp, skills=SKILLS):
    s = HookSession(sid, entry=entry, day="2026-03-10")
    s.shape(["Bash", "Skill", "Agent"])
    s.skill_listing(skills, described=False, continuation=True)
    s.agent_listing(AGENTS, builtin=["Plan"])
    return s


@pytest.fixture()
def estate(tmp_path):
    root = tmp_path / "in"
    s1 = listed_session("sess-s1", "claude-vscode", tmp_path)
    s1.call([("k1", "Skill", {"skill": "alpha", "args": SECRET})])
    s1.result("k1", None)
    s1.call([("k2", "Skill", {"skill": "alpha"})])
    s1.result("k2", None)
    s1.typed_command("gamma")
    s1.typed_command("clear")  # not a listed skill: ignored
    s1.call([("a1", "Agent", {"subagent_type": "worker-demo", "prompt": SECRET}), ("a2", "Agent", {"subagent_type": "worker-demo", "prompt": "x"})])
    s1.result("a1", None)
    s1.result("a2", None)
    for i in range(5):
        s1.call([(f"r{i}", "Agent", {"subagent_type": "refuse-demo", "prompt": "x"})])
        s1.result(f"r{i}", BLOCK_TEXT, HOOK_DECISION)
    for i in range(3):
        s1.call([(f"f{i}", "Agent", {"subagent_type": "few-demo", "prompt": "x"})])
        s1.result(f"f{i}", BLOCK_TEXT, HOOK_DECISION)
    s1.call([("g1", "Agent", {"subagent_type": "ghost-demo", "prompt": "x"})])
    s1.result("g1", None)
    s1.write(root / "proj-a" / "sess-s1.jsonl")
    s2 = listed_session("sess-s2", "sdk-cli", tmp_path)
    s2.typed_command("pack:beta")
    s2.call([("c1", "Bash", {"command": "ls"})])
    s2.result("c1", None)
    s2.write(root / "proj-b" / "sess-s2.jsonl")
    s3 = HookSession("sess-s3", entry="sdk-cli", day="2026-03-11")
    s3.shape(["Bash"])
    s3.call([("d1", "Bash", {"command": "ls"})])
    s3.result("d1", None)
    s3.write(root / "proj-b" / "sess-s3.jsonl")
    return tmp_path


def test_skills_are_judged_per_session_that_held_them(estate):
    sk = build_session_audit([estate / "in"])["skills"]
    assert (sk["sessions_with_listing"], sk["sessions_without_listing"]) == (2, 1)
    assert sk["distinct_listed"] == 5
    assert sk["invoked_at_least_once"] == 3  # alpha by the agent, gamma and pack:beta by the user's slash command
    assert sk["never_invoked_names"] == ["delta", "rare-crit"]
    rows = {r["skill"]: r for r in sk["rows"]}
    assert (rows["alpha"]["invoked_by_agent_in_sessions"], rows["alpha"]["agent_calls"], rows["alpha"]["invoked_by_slash_in_sessions"]) == (1, 2, 0)
    assert (rows["gamma"]["invoked_by_agent_in_sessions"], rows["gamma"]["invoked_by_slash_in_sessions"]) == (0, 1)
    assert rows["pack:beta"]["invoked_by_slash_in_sessions"] == 1 and rows["pack:beta"]["agent_calls"] == 0
    assert rows["alpha"]["listed_in_sessions"] == 2  # the session without a listing is not charged
    assert sk["invoked_but_not_listed_calls"] == 0


def test_slash_use_is_reported_apart_and_unlisted_commands_are_ignored(estate):
    sk = build_session_audit([estate / "in"])["skills"]
    assert (sk["sessions_invoking_any"], sk["sessions_invoking_via_agent_call"], sk["sessions_invoking_via_slash_only"]) == (2, 1, 1)
    assert sk["sessions_invoking_any_share"] == 1.0
    assert "clear" not in json.dumps(sk)


def test_exempt_skills_are_never_reported_unused(estate):
    sk = build_session_audit([estate / "in"], exempt_skills=["rare-crit"])["skills"]
    assert sk["never_invoked_names"] == ["delta"]
    assert sk["exempt_listed"] == ["rare-crit"]
    row = next(r for r in sk["rows"] if r["skill"] == "rare-crit")
    assert row["exempt"] and not row["never_invoked"]
    packs = {p["pack"]: p for p in sk["by_pack"]}
    assert packs["(local, no pack prefix)"]["exempt"] == 1
    assert pack_of("pack:beta") == "pack"


def test_listing_size_is_characters_with_a_stated_token_estimate(estate):
    sk = build_session_audit([estate / "in"])["skills"]
    size = sk["listing_size"]
    expected = sum(len(f"- {n}") + 1 + len("  (continuation line of the previous skill)") + 1 for n in SKILLS) - 1
    assert size["chars_median"] == expected
    assert size["tokens_median"] == tokens(expected) == round(expected / LISTING_CHARS_PER_TOKEN)
    assert "3.6" in size["rule"]
    # continuation lines are charged to their skill: nothing is left unattributed
    assert size["unattributed_chars_share"] == 0
    # s1 used alpha and gamma, s2 used pack:beta: the unused part differs per session and is not the whole listing
    assert 0 < size["unused_in_the_session_chars_median"] < expected
    assert size["never_invoked_anywhere_chars_median"] > 0


def test_share_among_substantive_sessions(estate):
    sk = build_session_audit([estate / "in"], substantive_calls=5)["skills"]
    assert (sk["substantive_sessions"], sk["substantive_sessions_invoking_any"]) == (1, 1)
    assert sk["substantive_share"] == 1.0
    by = {e["entrypoint"]: e for e in sk["by_entrypoint"]}
    assert by["claude-vscode"]["any_skill"] == 1 and by["sdk-cli"]["any_skill"] == 1


def test_agent_types_listed_dispatched_and_refused(estate):
    ag = build_session_audit([estate / "in"])["agent_types"]
    assert (ag["sessions_with_listing"], ag["distinct_listed"], ag["builtin_listed"]) == (2, 5, 1)
    assert ag["dispatched_at_least_once"] == 3 and ag["never_dispatched"] == 2
    assert ag["never_dispatched_names"] == ["Plan", "unused-demo"]
    rows = {r["agent_type"]: r for r in ag["rows"]}
    assert (rows["refuse-demo"]["dispatches"], rows["refuse-demo"]["refused"], rows["refuse-demo"]["refused_rate"]) == (5, 5, 1.0)
    assert rows["worker-demo"]["refused"] == 0
    assert rows["Plan"]["builtin"] is True
    assert ag["always_refused"] == ["refuse-demo"], "few-demo was refused 3 of 3 but has fewer than the minimum dispatches"
    assert ag["dispatches_of_types_not_listed"] == 1


def test_refused_threshold_and_minimum_are_options(estate):
    ag = build_session_audit([estate / "in"], refused_min=3)["agent_types"]
    assert set(ag["always_refused"]) == {"refuse-demo", "few-demo"}
    ag = build_session_audit([estate / "in"], refused_rate=1.01)["agent_types"]
    assert ag["always_refused"] == []


def test_a_cancelled_sibling_is_not_a_refusal(tmp_path):
    s = listed_session("sess-x", "cli", tmp_path)
    s.call([("x1", "Agent", {"subagent_type": "worker-demo", "prompt": "x"})])
    s.result("x1", "<tool_use_error>Cancelled: parallel tool call errored</tool_use_error>")
    s.write(tmp_path / "in" / "p" / "sess-x.jsonl")
    row = next(r for r in build_session_audit([tmp_path / "in"])["agent_types"]["rows"] if r["agent_type"] == "worker-demo")
    assert (row["dispatches"], row["errored"], row["refused"]) == (1, 1, 0)


def test_cli_prints_both_sections_and_honours_the_flags(estate, capsys, tmp_path):
    out = tmp_path / "out"
    exempt = tmp_path / "exempt.txt"
    exempt.write_text("# rare on purpose\nrare-crit\n", encoding="utf-8")
    code = main(["audit", str(estate / "in"), "--exempt-file", str(exempt), "--exempt-skill", "delta", "--refused-min", "3",
                 "--json", str(out / "a.json"), "--md", str(out / "a.md"), "--html", str(out / "a.html"), "--no-step-summary"])
    text = capsys.readouterr().out
    assert code == 0
    assert "Skills held and never used" in text and "Agent types held and never dispatched" in text
    assert "Offered but always refused" in text and "few-demo" in text
    assert "(kept on purpose, never reported as unused): delta, rare-crit." in text
    data = json.loads((out / "a.json").read_text(encoding="utf-8"))
    assert data["skills"]["never_invoked"] == 0 and sorted(data["skills"]["exempt_listed"]) == ["delta", "rare-crit"]
    blobs = [text, (out / "a.json").read_text(encoding="utf-8"), (out / "a.md").read_text(encoding="utf-8"), (out / "a.html").read_text(encoding="utf-8")]
    for blob in blobs:
        assert SECRET not in blob
        assert "alpha" in blob
    exempt.write_text(json.dumps(["gamma"]), encoding="utf-8")
    assert main(["audit", str(estate / "in"), "--exempt-file", str(exempt), "--no-step-summary"]) == 0
    capsys.readouterr()
    assert main(["audit", str(estate / "in"), "--exempt-file", str(tmp_path / "missing.txt"), "--no-step-summary"]) == 64
    assert "--exempt-file could not be read" in capsys.readouterr().err


def test_sessions_without_a_listing_add_no_section(tmp_path, capsys):
    s = HookSession("sess-plain", day="2026-03-10")
    s.shape(["Bash"])
    s.call([("p1", "Bash", {"command": "ls"})])
    s.result("p1", None)
    s.write(tmp_path / "in" / "p" / "sess-plain.jsonl")
    assert main(["audit", str(tmp_path / "in"), "--no-step-summary"]) == 0
    text = capsys.readouterr().out
    assert "Skills held and never used" not in text
    audit = build_session_audit([tmp_path / "in"])
    assert audit["skills"]["sessions_with_listing"] == 0 and audit["agent_types"]["sessions_with_listing"] == 0


def test_readme_skill_and_agent_examples_are_the_real_output(estate, capsys):
    from pathlib import Path

    readme = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8").replace("\r\n", "\n")
    shown = [b.split("```")[0] for b in readme.split("```text\n")[1:]]
    assert main(["audit", str(estate / "in"), "--exempt-skill", "rare-crit", "--no-step-summary"]) == 0
    out = capsys.readouterr().out
    for title in ("Skills held and never used", "Agent types held and never dispatched"):
        example = [b for b in shown if b.startswith(title)]
        assert len(example) == 1, f"the {title!r} example in the README is missing"
        for part in example[0].strip("\n").split("\n\n"):
            assert part in out, f"the {title!r} example in the README is stale"
