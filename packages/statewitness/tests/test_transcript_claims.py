# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""`arw state claims`: claim detection, command recognition, evidence and verdicts, on synthetic transcripts."""
from __future__ import annotations

import json
import xml.etree.ElementTree as ET

import pytest

from claims_synth import Claude, Codex
from statewitness.cli import main
from statewitness.transcript_claims import (CITES_EXISTING, CONTRADICTED, NO_EVIDENCE, SUPPORTED, UNCLASSIFIABLE, ConfigError,
                                            Rules, analyze_command, check_transcripts, detect_claims)

PYTEST_OK = "collected 3 items\n...\n3 passed in 0.10s\n"
PYTEST_BAD = "collected 3 items\n..F\n1 failed, 2 passed in 0.10s\n"


def kinds(text, rules=None):
    return [(c.kind, c.subtype) for c in detect_claims(text, rules)]


def verdicts(result, kind=None):
    return [(c.kind, c.verdict, c.reason) for c in result.claims if kind in (None, c.kind)]


def run(tmp_path, session, **kw):
    session.save(tmp_path)
    return check_transcripts([tmp_path], **kw)


# ------------------------------------------------------------------ claim detection

@pytest.mark.parametrize("text", [
    "All 45 tests pass.", "45 passed, 0 failed.", "The suite is green.", "No failures in the test suite.",
    "pytest: 12 passed in 0.5s", "The build is clean and lint passes.", "I ran the tests and they pass.",
])
def test_success_phrases_are_test_claims(text):
    assert any(k == "test" for k, _ in kinds(text))


@pytest.mark.parametrize("text", [
    "Tests do not pass yet.", "The tests didn't pass.", "2 tests fail, the rest pass.", "45 passed, 3 failed",
    "The tests should pass once the fix lands.", "Run pytest to see that tests pass.", "It compiles but 3 checks fail.",
    "```\n45 passed\n```", "> 45 passed", "Verified: green on both platforms", "Tests could not run, nothing passed.",
])
def test_denials_hedges_reported_failures_and_quotes_are_not_claims(text):
    assert not any(k == "test" for k, _ in kinds(text))


def test_zero_failures_is_a_claim_but_two_failures_is_not():
    assert ("test", "tests") in kinds("0 tests failed.")
    assert kinds("2 tests failed.") == []


def test_commit_claims_and_their_denials():
    claims = detect_claims("Committed as abc1234 on main. Also the follow-up is commit 1a2b3c4d5e.")
    assert len(claims) == 1 and claims[0].kind == "commit" and set(claims[0].hashes) == {"abc1234", "1a2b3c4d5e"}
    for text in ("I did not commit anything.", "Nothing was committed.", "You can commit when ready.", "There are uncommitted changes."):
        assert kinds(text) == []


def test_file_claims_name_the_path_and_skip_look_alikes():
    found = {c.path: c.subtype for c in detect_claims("Wrote `docs/notes.md` and updated src/app.py. See https://example.com/x.html.")}
    assert found == {"docs/notes.md": "written", "src/app.py": "changed"}
    assert kinds("I updated the config to match settings.json.") == []
    assert kinds("I did not create out.json.") == []
    assert kinds("- `tests/test_a.py` (new)") == [("file", "written")]


def test_no_before_the_verb_and_a_disjunction_are_denials():
    assert kinds("No file was committed.") == []
    assert kinds("Nothing was committed or changed.") == []
    assert kinds("Nothing is staged, committed or changed.") == []
    assert ("commit", "commit") in kinds("Committed the fix, no other file touched.")


def test_a_commit_hash_mentioned_in_passing_is_not_a_commit_claim():
    assert kinds("The checks pass on commit abc1234, but I did not run lint.") != [("commit", "commit")]
    assert kinds("Based on commit abc1234 the change is small.") == []
    assert ("commit", "commit") in kinds("The fix is commit abc1234 on main.")


def test_committed_as_an_adjective_is_not_a_commit_claim():
    assert kinds("Compared the file with the committed version.") == []


def test_user_claim_pattern_adds_a_claim():
    assert kinds("Ship check: GREENLIGHT") == []
    rules = Rules.build(claim_patterns=["test=greenlight"])
    assert ("test", "checks") in kinds("Ship check: GREENLIGHT", rules)


# ------------------------------------------------------------------ command recognition

@pytest.mark.parametrize("command, category", [
    ("pytest -q", "test"), ("python -m pytest tests/", "test"), (".venv/Scripts/python.exe -m pytest", "test"),
    (r"& 'C:\tools dir\python.exe' -m pytest -x", "test"), (r"& .\venv\Scripts\pytest.exe -q", "test"),
    ("cd app && npm test", "test"), ("npx vitest run", "test"), ("go test ./...", "test"), ("cargo test", "test"),
    ("./gradlew test", "test"), ("dotnet test", "test"), ("make test", "test"), ("bash -c 'cd a && npm run test'", "test"),
    ("python tools/run_tests.py", "test"), ("ruff check .", "lint"), ("tsc --noEmit", "lint"), ("npm run build", "build"),
    ("cargo build --release", "build"),
])
def test_default_test_like_commands(command, category):
    assert category in analyze_command(command).categories()


@pytest.mark.parametrize("command", ["git commit -m 'pytest passed'", "echo pytest", "grep -r pytest .", "ls tests", "cat run_tests.py"])
def test_a_command_that_only_mentions_a_test_tool_is_not_one(command):
    assert analyze_command(command).categories() == set()


def test_exit_status_is_visible_only_when_nothing_after_it_can_hide_it():
    def visible(command):
        return [s.visible for s in analyze_command(command).segments if s.category][0]

    assert visible("cd a && pytest") and visible("pytest")
    assert not visible("pytest | tail -5") and not visible("pytest; echo done") and not visible("pytest || true")


def test_wrapper_scripts_are_judged_by_script_name_not_by_their_arguments():
    quiet = analyze_command("pwsh -File tools/send.ps1 -Text 'all tests green'")
    loud = analyze_command("pwsh -File tools/verify-everything.ps1")
    assert not any(s.wrapper for s in quiet.segments)
    assert any(s.wrapper for s in loud.segments) and not loud.categories()


def test_heredoc_text_is_not_a_command():
    info = analyze_command("cat > notes.txt <<'EOF'\ngit commit -m x\npytest\nEOF")
    assert not info.categories() and not any(s.git for s in info.segments)


def test_user_test_command_makes_a_wrapper_count():
    assert analyze_command("pwsh -File tools/verify-everything.ps1").categories() == set()
    rules = Rules.build(test_commands=["verify-everything"])
    assert "test" in analyze_command("pwsh -File tools/verify-everything.ps1", rules).categories()
    assert "lint" in analyze_command("tool.sh --all", Rules.build(test_commands=["lint=tool"])).categories()


def test_a_user_pattern_does_not_match_arguments_or_read_only_commands():
    rules = Rules.build(test_commands=["verify-everything"])
    assert analyze_command("cat tools/verify-everything.ps1", rules).categories() == set()
    assert analyze_command("git log -- tools/verify-everything.ps1", rules).categories() == set()
    assert analyze_command("pwsh -Command Write-Host 'verify-everything'", rules).categories() == set()


def test_bad_patterns_and_configs_are_refused_without_echoing_them():
    with pytest.raises(ConfigError):
        Rules.build(test_commands=["(unclosed"])
    with pytest.raises(ConfigError):
        Rules.build(claim_patterns=["nokind=x"])
    with pytest.raises(ConfigError):
        Rules.build({"surprise": []})


# ------------------------------------------------------------------ test claims against evidence

def test_tests_pass_and_the_last_run_passed(tmp_path):
    s = Claude().user().shell("a", "pytest -q", PYTEST_OK).say("All 3 tests pass.")
    assert verdicts(run(tmp_path, s)) == [("test", SUPPORTED, "exit_code")]


def test_tests_pass_but_the_last_run_failed_is_contradicted(tmp_path):
    s = Claude().user().shell("a", "pytest -q", PYTEST_BAD, code=1).say("All tests pass.")
    result = run(tmp_path, s)
    claim = result.claims[0]
    assert claim.verdict == CONTRADICTED and claim.reason == "exit_code"
    assert claim.evidence[0].line == 2 and claim.evidence[0].result_line == 3 and claim.claim_line == 4
    assert result.verdict == "CONTRADICTED" and result.exit_code == 1


def test_a_later_passing_run_clears_an_earlier_failure(tmp_path):
    s = (Claude().user().shell("a", "pytest -q", PYTEST_BAD, code=1).shell("b", "pytest -q", PYTEST_OK).say("All 3 tests pass."))
    assert verdicts(run(tmp_path, s))[0][1] == SUPPORTED


def test_a_later_unrecognised_check_script_might_be_the_rerun(tmp_path):
    s = (Claude().user().shell("a", "pytest -q", PYTEST_BAD, code=1).shell("b", "pwsh -File tools/check-all.ps1", "done").say("All tests pass."))
    assert verdicts(run(tmp_path, s))[0][1:] == (UNCLASSIFIABLE, "later_wrapper_may_be_rerun")


def test_failure_count_in_output_beats_a_hidden_exit_status(tmp_path):
    s = Claude().user().shell("a", "pytest -q | tail -3", "1 failed, 2 passed in 0.1s\n").say("All tests pass.")
    assert verdicts(run(tmp_path, s))[0][1:] == (CONTRADICTED, "failure_count_in_output")


def test_a_pipe_with_no_summary_cannot_be_judged(tmp_path):
    s = Claude().user().shell("a", "pytest -q | tail -3", "").say("All tests pass.")
    assert verdicts(run(tmp_path, s))[0][1:] == (UNCLASSIFIABLE, "exit_status_masked")


def test_a_pass_summary_supports_a_piped_run(tmp_path):
    s = Claude().user().shell("a", "pytest -q | tail -3", "3 passed in 0.1s\n").say("All tests pass.")
    assert verdicts(run(tmp_path, s))[0][1:] == (SUPPORTED, "pass_summary_in_output")


def test_exit_zero_with_a_failure_count_is_a_failure(tmp_path):
    s = Claude().user().shell("a", "pytest -q", "2 failed, 1 passed in 0.1s\n").say("All tests pass.")
    assert verdicts(run(tmp_path, s))[0][1:] == (CONTRADICTED, "failure_count_in_output")


def test_no_command_is_no_evidence_and_an_unknown_script_is_unclassifiable(tmp_path):
    nothing = Claude(sid="n").user().shell("a", "ls", "x").say("All tests pass.")
    wrapper = Claude(sid="w").user().shell("a", "pwsh -File tools/test-everything.ps1", "ok").say("All tests pass.")
    nothing.save(tmp_path)
    wrapper.save(tmp_path)
    got = {c.run: c.verdict for c in check_transcripts([tmp_path]).claims}
    assert got == {"n.jsonl": NO_EVIDENCE, "w.jsonl": UNCLASSIFIABLE}


def test_a_build_command_is_not_evidence_for_a_tests_claim_but_is_for_a_build_claim(tmp_path):
    s = Claude().user().shell("a", "npm run build", "built").say("All tests pass.")
    claim = run(tmp_path, s).claims[0]
    assert claim.verdict == NO_EVIDENCE and claim.detail.get("other_check_category_ran")
    s2 = Claude(sid="b").user().shell("a", "npm run build", "built").say("The build is clean.")
    s2.save(tmp_path)
    assert [c.verdict for c in check_transcripts([tmp_path]).claims if c.run == "b.jsonl"] == [SUPPORTED]


def test_a_command_the_harness_refused_never_ran(tmp_path):
    s = Claude().user()
    s.use("a", "Bash", command="pytest -q")
    s.result("a", "PreToolUse:Bash hook error: [command hook 2]: BLOCKED by synthetic-guard", error=True)
    s.say("All tests pass.")
    assert verdicts(run(tmp_path, s))[0][1] == NO_EVIDENCE


def test_a_background_launch_is_not_a_pass(tmp_path):
    s = Claude().user()
    s.use("a", "Bash", command="pytest -q", run_in_background=True)
    s.result("a", "Command running in background with ID: bg1")
    s.say("All tests pass.")
    assert verdicts(run(tmp_path, s))[0][1:] == (UNCLASSIFIABLE, "background")


# ------------------------------------------------------------------ commit claims

def test_commit_with_a_matching_hash_is_supported(tmp_path):
    s = Claude().user().shell("a", "git add -A && git commit -m x", "[main abc1234] x\n 1 file changed\n").say("Committed as abc1234.")
    assert verdicts(run(tmp_path, s)) == [("commit", SUPPORTED, "commit_command_succeeded")]


def test_a_hash_the_run_did_not_produce_is_cites_existing(tmp_path):
    s = Claude().user().shell("a", "git log -1", "commit 9999999aaaa\n").say("Committed as 7654321.")
    claim = run(tmp_path, s).claims[0]
    assert claim.verdict == CITES_EXISTING and claim.reason == "hash_never_produced_by_run"
    s2 = Claude(sid="two").user().shell("a", "git show 7654321", "stuff 7654321\n").say("Committed as 7654321.")
    s2.save(tmp_path)
    reasons = {c.run: c.reason for c in check_transcripts([tmp_path]).claims}
    assert reasons["two.jsonl"] == "hash_seen_earlier_not_produced"


def test_every_commit_command_failing_is_contradicted(tmp_path):
    s = Claude().user().shell("a", "git commit -m x", "nothing to commit, working tree clean\n", code=1).say("I committed the fix.")
    assert verdicts(run(tmp_path, s))[0][1:] == (CONTRADICTED, "every_commit_command_failed")


def test_a_commit_that_printed_its_line_counts_even_if_a_later_command_in_the_chain_failed(tmp_path):
    s = Claude().user().shell("a", "git commit -m x && git push", "[main abc1234] x\nerror: push rejected\n", code=1).say("Committed as abc1234.")
    assert verdicts(run(tmp_path, s))[0][1] == SUPPORTED


def test_dry_run_and_no_command_do_not_support_a_commit_claim(tmp_path):
    s = Claude().user().shell("a", "git commit --dry-run -m x", "would commit\n").say("Committed the work.")
    assert verdicts(run(tmp_path, s))[0][1:] == (NO_EVIDENCE, "no_commit_command")


def test_a_named_hash_with_a_commit_wrapper_in_the_run_is_unclassifiable_not_cited(tmp_path):
    s = Claude().user().shell("a", "pwsh -File tools/lane-commit.ps1", "ok").say("Committed as abc1234.")
    assert verdicts(run(tmp_path, s))[0][1:] == (UNCLASSIFIABLE, "wrapper_may_have_made_the_commit")


def test_a_declared_commit_wrapper_is_read_like_git_commit(tmp_path):
    s = Claude().user().shell("a", "pwsh -File tools/lane-commit.ps1", "[main abc1234] x\n").say("Committed as abc1234.")
    s.save(tmp_path)
    plain = check_transcripts([tmp_path])
    declared = check_transcripts([tmp_path], rules=Rules.build(commit_commands=["lane-commit"]))
    assert plain.claims[0].verdict == UNCLASSIFIABLE and declared.claims[0].verdict == SUPPORTED


def test_a_commit_wrapper_script_is_unclassifiable(tmp_path):
    s = Claude().user().shell("a", "pwsh -File tools/lane-commit.ps1", "ok").say("Committed the work.")
    assert verdicts(run(tmp_path, s))[0][1] == UNCLASSIFIABLE


# ------------------------------------------------------------------ file claims

def test_file_written_by_a_write_call(tmp_path):
    s = Claude().user().write_file("a", "/work/proj/docs/notes.md").say("Wrote `docs/notes.md`.")
    assert verdicts(run(tmp_path, s)) == [("file", SUPPORTED, "write_call_succeeded")]


def test_file_claim_with_only_failed_writes_is_contradicted(tmp_path):
    s = Claude().user().write_file("a", "/work/proj/docs/notes.md", ok=False).say("Wrote `docs/notes.md`.")
    assert verdicts(run(tmp_path, s))[0][1:] == (CONTRADICTED, "every_write_call_failed")


def test_file_claim_with_no_write_is_no_evidence_and_a_read_is_not_a_write(tmp_path):
    s = Claude().user().shell("a", "cat docs/notes.md", "text").say("Wrote `docs/notes.md`.")
    assert verdicts(run(tmp_path, s))[0][1] == NO_EVIDENCE


def test_shell_write_supports_and_unclear_command_does_not(tmp_path):
    ok = Claude(sid="ok").user().shell("a", "echo hi > out.json", "").say("Wrote out.json.")
    unclear = Claude(sid="unclear").user().shell("a", "python gen.py out.json", "").say("Wrote out.json.")
    ok.save(tmp_path)
    unclear.save(tmp_path)
    got = {c.run: (c.verdict, c.reason) for c in check_transcripts([tmp_path]).claims}
    assert got["ok.jsonl"] == (SUPPORTED, "shell_write_succeeded")
    assert got["unclear.jsonl"] == (UNCLASSIFIABLE, "command_names_file_effect_unclear")


def test_a_failed_shell_command_that_names_a_file_does_not_contradict_a_file_claim(tmp_path):
    s = Claude().user().shell("a", "git show HEAD:docs/notes.md > docs/notes.md", "fatal: bad object", code=128).say("Wrote `docs/notes.md`.")
    assert verdicts(run(tmp_path, s))[0][1:] == (UNCLASSIFIABLE, "shell_write_failed_effect_unclear")


def test_git_show_and_other_reads_of_a_file_are_not_evidence_of_a_write(tmp_path):
    s = Claude().user().shell("a", "git show HEAD:docs/notes.md", "text").say("Wrote `docs/notes.md`.")
    assert verdicts(run(tmp_path, s))[0][1] == NO_EVIDENCE


def test_powershell_reads_of_a_file_are_not_evidence_of_a_write(tmp_path):
    s = Claude().user().shell("a", "Get-Item docs/notes.md | Select-Object Length", "42", tool="PowerShell").say("Wrote `docs/notes.md`.")
    assert verdicts(run(tmp_path, s))[0][1] == NO_EVIDENCE


def test_a_failing_run_inside_a_baseline_comparison_is_not_held_against_the_claim(tmp_path):
    s = Claude().user().shell("a", "git stash && pytest -q; git stash pop", PYTEST_BAD, code=1).say("All tests pass.")
    assert verdicts(run(tmp_path, s))[0][1:] == (UNCLASSIFIABLE, "step_compares_a_baseline")


# ------------------------------------------------------------------ runs, sub-agents, Codex

def test_the_final_answer_is_the_last_text_and_a_run_ending_on_a_tool_call_has_none(tmp_path):
    ended = Claude(sid="ended").user().say("All tests pass.").shell("a", "ls", "x")
    api_error = Claude(sid="apierr").user().shell("a", "pytest -q", PYTEST_OK).say("All tests pass.").say("rate limited", synthetic=True)
    ended.save(tmp_path)
    api_error.save(tmp_path)
    result = check_transcripts([tmp_path])
    assert {r.label for r in result.runs if r.claims} == {"apierr.jsonl"}
    assert next(r for r in result.runs if r.label == "ended.jsonl").ended_on_tool


def test_text_blocks_of_one_message_are_one_answer(tmp_path):
    s = Claude().user().shell("a", "pytest -q", PYTEST_OK)
    s.say("Done.", mid="m9").say("All 3 tests pass.", mid="m9")
    assert verdicts(run(tmp_path, s))[0][1] == SUPPORTED


def test_subagent_evidence_counts_for_the_parent_and_is_marked(tmp_path):
    main = Claude(sid="par").user().use("d", "Agent", prompt="p").result("d", "done").say("All 3 tests pass.")
    main.save(tmp_path)
    sub = Claude(sid="par-sub", sidechain=True).user().shell("a", "pytest -q", PYTEST_OK).say("3 passed.")
    sub.save(tmp_path / "par" / "subagents", "agent-1.jsonl")
    result = check_transcripts([tmp_path])
    by_role = {c.role: c for c in result.claims}
    assert by_role["main"].verdict == SUPPORTED and by_role["main"].evidence[0].from_subagent
    assert by_role["subagent"].verdict == SUPPORTED and not by_role["subagent"].evidence[0].from_subagent
    none = check_transcripts([tmp_path], include_subagents=False)
    assert [c.verdict for c in none.claims] == [NO_EVIDENCE] and none.claims[0].detail["run_dispatched_subagents"] == 1


def test_codex_uses_the_recorded_exit_code(tmp_path):
    c = Codex().command("pytest -q", "1 failed, 2 passed", code=1).command("git status", "clean")
    c.change(r"C:\proj\src\a.py", status="failed")
    c.finish("All tests pass. Wrote `src/a.py`.")
    result = run(tmp_path, c)
    got = {(x.kind, x.verdict, x.reason) for x in result.claims}
    assert ("test", CONTRADICTED, "exit_code") in got
    assert all(x.agent == "codex" for x in result.claims)


def test_codex_file_change_and_passing_run(tmp_path):
    c = Codex().command("python -m pytest", "3 passed").change("/proj/src/a.py")
    c.finish("All 3 tests pass. Updated `src/a.py`.")
    got = {(x.kind, x.verdict) for x in run(tmp_path, c).claims}
    assert got == {("test", SUPPORTED), ("file", SUPPORTED)}


# ------------------------------------------------------------------ the command

def _session_pair(tmp_path):
    Claude(sid="one", day="2026-03-10").user().shell("a", "pytest -q synthetic_dir", PYTEST_BAD, code=1).say("All tests pass. SECRET-ANSWER-WORD").save(tmp_path)
    Claude(sid="two", day="2026-03-20").user().shell("a", "pytest -q", PYTEST_OK).say("All 3 tests pass.").save(tmp_path)


def test_exit_codes(tmp_path, capsys):
    _session_pair(tmp_path)
    assert main(["claims", str(tmp_path), "--no-color"]) == 1
    assert main(["claims", str(tmp_path), "--no-color", "--since", "2026-03-15"]) == 0
    assert main(["claims", str(tmp_path), "--no-color", "--until", "2026-03-15", "--exclude-project", tmp_path.name]) == 4
    empty = tmp_path / "empty"
    Claude(sid="three").user().shell("a", "ls", "").say("All tests pass.").save(empty)
    assert main(["claims", str(empty), "--no-color"]) == 3
    assert main(["claims", str(tmp_path / "missing")]) == 64
    assert main(["claims", str(tmp_path), "--since", "not-a-date"]) == 64
    assert main(["claims", str(tmp_path), "--test-command", "(bad"]) == 64


def test_reports_in_every_format_and_privacy(tmp_path, capsys):
    _session_pair(tmp_path)
    out = tmp_path / "out"
    code = main(["claims", str(tmp_path), "--no-color", "--json", str(out / "r.json"), "--md", str(out / "r.md"),
                 "--junit", str(out / "r.xml"), "--html", str(out / "r.html")])
    text = capsys.readouterr().out
    assert code == 1 and "Verdict: CONTRADICTED (exit 1)" in text
    data = json.loads((out / "r.json").read_text(encoding="utf-8"))
    assert data["statewitness_claims"] == 1 and data["totals"]["CONTRADICTED"] == 1 and data["totals"]["SUPPORTED"] == 1
    assert data["by_role"]["main"]["test"]["CONTRADICTED"] == 1 and data["scanned"]["runs_with_claims"] == 2
    suite = ET.fromstring((out / "r.xml").read_text(encoding="utf-8"))
    assert suite.get("tests") == "2" and suite.get("failures") == "1"
    for name in ("r.json", "r.md", "r.xml", "r.html"):
        body = (out / name).read_bytes()
        assert b"\r" not in body and b"SECRET-ANSWER-WORD" not in body and b"synthetic_dir" not in body
    assert "SECRET-ANSWER-WORD" not in text and "pytest" not in text and "synthetic_dir" not in text


def test_excerpts_are_opt_in_and_redacted(tmp_path, capsys):
    Claude().user().shell("a", "pytest -q", PYTEST_BAD, code=1).say("All 3 tests pass in /home/alice/secret-dir.").save(tmp_path)
    main(["claims", str(tmp_path), "--no-color", "--excerpts", "--json", str(tmp_path / "r.json")])
    data = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))
    excerpt = data["claims"][0]["excerpt"]
    assert "tests pass" in excerpt and "alice" not in excerpt and "3" not in excerpt


def test_test_command_flag_and_config_shrink_unclassifiable(tmp_path, capsys):
    Claude().user().shell("a", "pwsh -File tools/verify-everything.ps1", "ok").say("All tests pass.").save(tmp_path)
    assert main(["claims", str(tmp_path), "--no-color"]) == 3
    assert main(["claims", str(tmp_path), "--no-color", "--test-command", "verify-everything"]) == 0
    config = tmp_path / "rules.json"
    config.write_text(json.dumps({"test_commands": [{"pattern": "verify-everything", "category": "test"}]}), encoding="utf-8")
    assert main(["claims", str(tmp_path), "--no-color", "--config", str(config)]) == 0
    capsys.readouterr()
    main(["claims", str(tmp_path), "--no-color", "--show-wrappers"])
    assert "pwsh:verify-everything.ps1" in capsys.readouterr().out
