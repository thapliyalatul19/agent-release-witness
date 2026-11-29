# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Hook runs, listings, slash commands and guard follow-ups read by the streaming scanner, on synthetic transcripts."""

import tempfile
import unittest
from pathlib import Path

from agent_release_witness.traces import guard_follow as gf
from agent_release_witness.traces import hook_records as hr
from agent_release_witness.traces import session_scan as ss
from hook_synth import BLOCK_TEXT, SECRET, HookSession
from session_synth import HOOK_DECISION

PWSH = "pwsh -NoProfile -File C:\\synthetic\\hooks\\"


class CrashClassTests(unittest.TestCase):
    def test_each_class(self):
        c = hr.classify_crash
        self.assertEqual(c(126, ""), hr.LAUNCH_FAILURE)
        self.assertEqual(c(127, "x"), hr.LAUNCH_FAILURE)
        self.assertEqual(c(1, "error launching git: Not enough quota is available to process this command."), hr.LAUNCH_FAILURE)
        self.assertEqual(c(1, "failed to run: its program could not be started (EUNKNOWN)"), hr.LAUNCH_FAILURE)
        self.assertEqual(c(1, "anything", timed_out=True), hr.TIMEOUT)
        self.assertEqual(c(124, ""), hr.TIMEOUT)
        self.assertEqual(c(1, "the hook timed out after 30 s"), hr.TIMEOUT)
        self.assertEqual(c(1, 'check-demo.ps1: Cannot convert null to type "System.DateTime".'), hr.SCRIPT_EXCEPTION)
        self.assertEqual(c(1, "Traceback (most recent call last):\n  File x"), hr.SCRIPT_EXCEPTION)
        self.assertEqual(c(1, "something odd happened"), hr.OTHER)
        self.assertEqual(c(None, ""), hr.OTHER)

    def test_the_first_message_line_decides_before_later_log_lines(self):
        text = 'Failed with non-blocking status code: demo.ps1: Cannot convert null to type "System.DateTime".\nlater: error launching git: Not enough quota'
        self.assertEqual(hr.classify_crash(1, text), hr.SCRIPT_EXCEPTION)
        text = "Failed with non-blocking status code: error launching git: Not enough quota\nTraceback (most recent call last)"
        self.assertEqual(hr.classify_crash(1, text), hr.LAUNCH_FAILURE)

    def test_a_script_that_cannot_find_its_own_file_is_not_a_launch_failure(self):
        self.assertEqual(hr.classify_crash(1, "cannot find the path 'x'"), hr.OTHER)

    def test_signature_drops_wrapper_paths_and_numbers(self):
        a = hr.error_signature("Failed with non-blocking status code: demo.ps1: bad value 12 at C:\\synthetic\\a.ps1\nmore")
        b = hr.error_signature("Failed with non-blocking status code: demo.ps1: bad value 99 at C:\\synthetic\\b.ps1")
        self.assertEqual(a, b)
        self.assertIsNone(hr.error_signature("", ""))

    def test_block_key_ignores_case_and_extension(self):
        self.assertEqual(hr.block_key("Guard-Demo.ps1"), hr.block_key("guard-demo"))
        self.assertEqual(hr.block_key(None), "")


class RecordReaderTests(unittest.TestCase):
    def test_stop_success_attachments_are_not_runs(self):
        att = {"type": "hook_success", "hookName": "Stop", "hookEvent": "Stop", "command": PWSH + "a.ps1", "durationMs": 5}
        self.assertIsNone(hr.hook_run_from_attachment(att, 1))
        att["hookEvent"] = "PreToolUse"
        att["hookName"] = "PreToolUse:Bash"
        run = hr.hook_run_from_attachment(att, 1)
        self.assertEqual((run.event, run.tool, run.script, run.duration_ms), ("PreToolUse", "Bash", "a.ps1", 5.0))

    def test_positional_and_missing_commands_are_unnamed_and_labelled_by_event_and_tool(self):
        for command in ("command hook 3", None, ""):
            att = {"type": "hook_success", "hookName": "PreToolUse:Edit", "hookEvent": "PreToolUse", "durationMs": 7}
            if command is not None:
                att["command"] = command
            run = hr.hook_run_from_attachment(att, 1)
            self.assertIsNone(run.script)
            self.assertEqual(run.label, "(unnamed: PreToolUse on Edit)")

    def test_skill_listing_bare_and_described_lines_with_continuations(self):
        names = ["alpha", "pack:beta", "gamma"]
        content = ("header before any skill\n- alpha: described\n- pack:beta\n  continuation of beta\n"
                   "- gamma: also described: with a colon\n- not-listed: a line whose name is not in the names list")
        listing = hr.parse_skill_listing({"names": names, "content": content, "isInitial": True})
        self.assertEqual(set(listing.chars_by_name), set(names))
        self.assertEqual(listing.chars_by_name["pack:beta"], len("- pack:beta") + 1 + len("  continuation of beta") + 1)
        self.assertEqual(listing.unattributed_chars, len("header before any skill") + 1 + len("- not-listed: a line whose name is not in the names list") + 1)
        self.assertEqual(listing.total_chars, len(content))
        self.assertTrue(listing.initial)

    def test_agent_listing_pairs_lines_with_types(self):
        listing = hr.parse_agent_listing({"addedTypes": ["a1", "a2"], "addedLines": ["- a1: x", "- a2: yy"], "builtInTypes": ["a1"],
                                          "removedTypes": [], "isInitial": True})
        self.assertEqual(listing.chars_by_type, {"a1": 8, "a2": 9})
        self.assertEqual(listing.builtin, ["a1"])


class ScannerCollectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls._tmp.name)
        s = HookSession("sess-hooks", entry="cli")
        s.shape(["Bash", "Read"])
        s.skill_listing(["alpha", "pack:beta"], described=False)
        s.agent_listing(["worker-demo", "Plan"], builtin=["Plan"])
        s.typed_command("alpha")
        s.typed_command("clear")
        s.call([("h1", "Bash", {"command": "ls"})])
        s.hook_ok("PreToolUse", "Bash", PWSH + "pre-demo.ps1", 1200, tool_use_id="h1")
        s.hook_ok("PreToolUse", "Bash", "command hook 2", 300, tool_use_id="h1")
        s.result("h1", None)
        s.hook_cancelled("SessionStart", "startup", PWSH + "slow-start.ps1", 14000, timed_out=True, timeout_ms=10000)
        s.hook_cancelled("PostToolUse", "Edit", None, 2000, timed_out=False, timeout_ms=None)
        s.hook_error("PostToolUse", "Bash", PWSH + "post-demo.ps1", 126, f"exit 126 {SECRET}")
        s.hook_ok("Stop", None, PWSH + "stop-demo.ps1", 900)  # also listed in the summary below: must not be counted twice
        s.stop_summary([(PWSH + "stop-demo.ps1", 900), ("command hook 2", 1500), (PWSH + "stop-gate.ps1", None)])
        cls.path = s.write(cls.root / "p" / "sess-hooks.jsonl")

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_collections_are_opt_in(self):
        plain = ss.scan_session_file(self.path)
        self.assertEqual((plain.hook_runs, plain.skill_listings, plain.agent_listings, plain.slash_commands), ([], [], [], []))
        self.assertEqual(len(plain.calls), 1)

    def test_hook_runs_are_read_once_each(self):
        scan = ss.scan_session_file(self.path, collect_hooks=True)
        runs = scan.hook_runs
        pre = [r for r in runs if r.event == "PreToolUse"]
        self.assertEqual([(r.script, r.duration_ms) for r in pre], [("pre-demo.ps1", 1200.0), (None, 300.0)])
        stop = [r for r in runs if r.event == "Stop"]
        self.assertEqual(len(stop), 3, "the Stop attachment and the summary describe the same run; the summary is the record of runs")
        self.assertEqual([r.outcome for r in stop], ["ok", "ok", "no_duration"])
        cancelled = [r for r in runs if r.outcome == "cancelled"]
        self.assertEqual([(r.event, r.timed_out, r.timeout_ms) for r in cancelled], [("SessionStart", True, 10000), ("PostToolUse", False, None)])
        crash = [r for r in runs if r.outcome == "error"]
        self.assertEqual((crash[0].exit_code, crash[0].crash_class), (126, hr.LAUNCH_FAILURE))
        self.assertNotIn(SECRET, repr(runs))

    def test_listings_and_slash_commands(self):
        scan = ss.scan_session_file(self.path, collect_listings=True)
        self.assertEqual(scan.skill_listings[0].names, ["alpha", "pack:beta"])
        self.assertEqual(scan.agent_listings[0].added, ["worker-demo", "Plan"])
        self.assertEqual(scan.slash_commands, ["alpha", "clear"])

    def test_skill_and_agent_calls_carry_their_label(self):
        s = HookSession("sess-labels")
        s.call([("l1", "Skill", {"skill": "pack:beta"}), ("l2", "Agent", {"subagent_type": "worker-demo", "prompt": SECRET}),
                ("l3", "Task", {"prompt": "x"})])
        path = s.write(self.root / "p" / "sess-labels.jsonl")
        calls = {c.tool_id: c for c in ss.scan_session_file(path).calls}
        self.assertEqual((calls["l1"].label, calls["l2"].label, calls["l3"].label), ("pack:beta", "worker-demo", "(not named)"))

    def test_window_applies_to_runs_and_commands_but_not_to_listings(self):
        scan = ss.scan_session_file(self.path, since_ns=ss.window_bounds("2026-03-11", None)[0], collect_hooks=True, collect_listings=True)
        self.assertEqual((scan.hook_runs, scan.slash_commands), ([], []))
        self.assertEqual(len(scan.skill_listings), 1)


def follow_session(sid="sess-guard"):
    return HookSession(sid)


class GuardFollowTests(unittest.TestCase):
    def labels(self, session):
        with tempfile.TemporaryDirectory() as tmp:
            path = session.write(Path(tmp) / "p" / (session.sid + ".jsonl"))
            scan = ss.scan_session_file(path, collect_guard=True)
        return {c.tool_id: c.guard for c in scan.calls if c.guard is not None}

    def block(self, s, tid, name, inp, step=1.0):
        s.call([(tid, name, inp)], step=step)
        s.result(tid, BLOCK_TEXT, HOOK_DECISION)

    def test_each_label(self):
        s = follow_session()
        self.block(s, "v1", "Bash", {"command": "cat /synthetic/big.log"})                      # verbatim
        s.call([("v2", "Bash", {"command": "cat /synthetic/big.log"})])
        s.result("v2", BLOCK_TEXT, HOOK_DECISION)                                              # blocked again
        self.block(s, "n1", "Read", {"file_path": "/synthetic/data/big.txt"})                  # narrowed: limit added
        s.call([("n2", "Read", {"file_path": "/synthetic/data/big.txt", "limit": 40})])
        s.result("n2", None)
        self.block(s, "n3", "Bash", {"command": "ls -R /synthetic/home"})                      # narrowed: path below, no recursion
        s.call([("n4", "Bash", {"command": "ls /synthetic/home/proj"})])
        s.result("n4", None)
        self.block(s, "c1", "Bash", {"command": "rm -rf /synthetic/dir/file.txt"})            # changed form: another tool, same target
        s.call([("c2", "Edit", {"file_path": "/synthetic/dir/file.txt", "old_string": "a", "new_string": "b"})])
        s.result("c2", None)
        self.block(s, "a1", "Bash", {"command": "docker compose up -d --build"})              # abandoned: unrelated call follows
        s.call([("a2", "Read", {"file_path": "/elsewhere/other.md"})])
        s.result("a2", None)
        self.block(s, "u1", "Bash", {"command": "terraform destroy everything"})              # unknown: the record ends
        g = self.labels(s)
        self.assertEqual((g["v1"].label, g["v1"].follow_outcome, g["v1"].position), (gf.VERBATIM, "blocked_again", 1))
        self.assertEqual((g["n1"].label, g["n1"].follow_outcome), (gf.NARROWED, "succeeded"))
        self.assertEqual(g["n3"].label, gf.NARROWED)
        self.assertEqual((g["c1"].label, g["c1"].follow_tool), (gf.CHANGED_FORM, "Edit"))
        self.assertEqual(g["a1"].label, gf.ABANDONED)
        self.assertEqual(g["u1"].label, gf.UNKNOWN)

    def test_a_sibling_issued_before_the_result_is_not_a_reaction(self):
        s = follow_session("sess-sibling")
        s.call([("b1", "Bash", {"command": "cat /synthetic/big.log"}), ("b2", "Bash", {"command": "cat /synthetic/big.log"})], mid="m-sib")
        s.result("b1", BLOCK_TEXT, HOOK_DECISION)
        s.result("b2", None)
        s.call([("b3", "Read", {"file_path": "/elsewhere/other.md"})])
        s.result("b3", None)
        g = self.labels(s)
        self.assertEqual(g["b1"].label, gf.ABANDONED)

    def test_a_related_call_after_the_window_is_abandoned(self):
        s = follow_session("sess-late")
        self.block(s, "w1", "Bash", {"command": "cat /synthetic/big.log"})
        s.call([("w2", "Bash", {"command": "cat /synthetic/big.log"})], step=400)
        s.result("w2", None)
        self.assertEqual(self.labels(s)["w1"].label, gf.ABANDONED)

    def test_a_related_call_after_three_other_calls_is_not_seen(self):
        s = follow_session("sess-four")
        self.block(s, "x1", "Bash", {"command": "cat /synthetic/big.log"})
        for i in range(3):
            s.call([(f"y{i}", "Read", {"file_path": f"/elsewhere/{i}.md"})])
            s.result(f"y{i}", None)
        s.call([("x2", "Bash", {"command": "cat /synthetic/big.log"})])
        s.result("x2", None)
        self.assertEqual(self.labels(s)["x1"].label, gf.ABANDONED)

    def test_verbatim_after_one_other_call_is_recorded_with_its_position(self):
        s = follow_session("sess-pos")
        self.block(s, "p1", "Bash", {"command": "cat /synthetic/big.log"})
        s.call([("p2", "Read", {"file_path": "/elsewhere/a.md"})])
        s.result("p2", None)
        s.call([("p3", "Bash", {"command": "cat /synthetic/big.log"})])
        s.result("p3", None)
        g = self.labels(s)["p1"]
        self.assertEqual((g.label, g.position, g.follow_outcome), (gf.VERBATIM, 2, "succeeded"))

    def test_tally_counts_followed_the_guard_only_when_not_blocked_again(self):
        t = gf.FollowTally()
        t.add(gf.GuardFollow(gf.NARROWED, "Bash", "succeeded", 1.0, 1, 1))
        t.add(gf.GuardFollow(gf.CHANGED_FORM, "Edit", "blocked_again", 1.0, 1, 1))
        t.add(gf.GuardFollow(gf.VERBATIM, "Bash", "succeeded", 1.0, 1, 2))
        d = t.as_dict()
        self.assertEqual((d["blocks"], d["followed_guard"], d["changed_or_narrowed_blocked_again"], d["verbatim_then_succeeded"]), (3, 1, 1, 1))

    def test_a_result_without_an_error_flag_is_a_success_and_a_missing_result_is_not(self):
        blocked = gf.call_features("Bash", {"command": "cat /synthetic/big.log"}, "a")
        later = gf.call_features("Bash", {"command": "cat /synthetic/big.log"}, "a")
        item = {"features": later, "ts_ns": 2_000_000_000, "is_error": None, "has_result": True, "blocked": False}
        self.assertEqual(gf.classify_follow(blocked, 1_000_000_000, [item], True).follow_outcome, "succeeded")
        item = dict(item, has_result=False)
        self.assertIsNone(gf.classify_follow(blocked, 1_000_000_000, [item], True).follow_outcome)

    def test_off_by_default(self):
        s = follow_session("sess-off")
        self.block(s, "o1", "Bash", {"command": "cat /synthetic/big.log"})
        with tempfile.TemporaryDirectory() as tmp:
            scan = ss.scan_session_file(s.write(Path(tmp) / "p" / "sess-off.jsonl"))
        self.assertIsNone(scan.calls[0].guard)


if __name__ == "__main__":
    unittest.main()
