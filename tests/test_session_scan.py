# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""The streaming session scanner and the error classifier, on hand-written synthetic transcripts."""

import json
import tempfile
import unittest
from pathlib import Path

from agent_release_witness.traces import error_classes as ec
from agent_release_witness.traces import session_scan as ss
from session_synth import SECRET, Session, build_estate


class ScannerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls._tmp.name)
        cls.paths = build_estate(cls.root)
        cls.main = ss.scan_session_file(cls.paths["a"])

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def by_id(self, scan=None):
        return {c.tool_id: c for c in (scan or self.main).calls}

    def test_offered_tools_come_from_the_request_list_and_deferred_lists(self):
        scan = self.main
        self.assertTrue(scan.offered_known and scan.request_list_known)
        self.assertEqual(set(scan.offered), {"Bash", "Read", "Edit", "mcp__srvone__alpha", "mcp__srvone__beta",
                                             "mcp__srvtwo__gamma", "mcp__srvtwo__delta"})
        self.assertEqual(scan.offered["Bash"].source, "request_tool_list")
        self.assertTrue(scan.offered["Bash"].eager and scan.offered["Bash"].schema_chars > 0)
        self.assertFalse(scan.offered["mcp__srvtwo__gamma"].eager)
        self.assertGreater(scan.offered["mcp__srvtwo__gamma"].listing_chars, 10)

    def test_deferred_record_entries_carry_schema_size(self):
        s = Session("sess-rec")
        s.deferred_record(["mcp__r__one"])
        s.deferred_delta(["mcp__r__one", "mcp__r__two"], removed=["mcp__r__two"])
        s.call([("r1", "mcp__r__one", {})])
        s.result("r1", None)
        with tempfile.TemporaryDirectory() as tmp:
            scan = ss.scan_session_file(s.write(Path(tmp) / "p" / "sess-rec.jsonl"))
        self.assertEqual(set(scan.offered), {"mcp__r__one"})  # the removed name is gone
        self.assertGreater(scan.offered["mcp__r__one"].schema_chars, 0)
        self.assertFalse(scan.request_list_known)

    def test_no_list_is_a_missing_measurement_not_an_empty_list(self):
        scan = ss.scan_session_file(self.paths["c"])
        self.assertFalse(scan.offered_known)
        self.assertEqual(scan.offered, {})
        self.assertFalse(scan.calls[0].offer_checkable)  # a built-in name cannot be checked without a request list

    def test_structure_first_classification(self):
        c = self.by_id()
        self.assertEqual((c["a1"].classification.error_class, c["a1"].classification.basis), (ec.HOOK_BLOCK, "permissionDecision"))
        self.assertEqual(c["a1"].classification.hook, "guard-demo")
        self.assertEqual(c["a2"].classification.error_class, ec.PERMISSION)
        # an accepted-by-hook call that errored is the tool's own failure, not a block
        self.assertEqual(c["a3"].classification.error_class, ec.TOOL_FAILURE)
        self.assertEqual(c["a5"].classification.error_class, ec.HARNESS)
        self.assertEqual(c["a5"].classification.subtype, "unknown_tool")
        self.assertEqual(c["a6"].classification.error_class, ec.UNKNOWN)
        self.assertEqual(c["a8"].classification.error_class, ec.INTERRUPT)
        self.assertIsNone(c["a7"].classification)  # a successful call is not classified

    def test_text_patterns_when_no_structure(self):
        cases = {
            "PreToolUse:Bash hook error: [x]: BLOCKED by some-guard hook: no": (ec.HOOK_BLOCK, "some-guard"),
            "<tool_use_error>demo-gate: nope</tool_use_error>": (ec.HOOK_BLOCK, "demo-gate"),
            "Claude requested permissions to use Thing": (ec.PERMISSION, None),
            "InputValidationError: bad": (ec.HARNESS, None),
            "Exit code 1\nTraceback": (ec.TOOL_FAILURE, None),
            "File does not exist.": (ec.TOOL_FAILURE, None),
            "zzz": (ec.UNKNOWN, None),
        }
        for text, (klass, hook) in cases.items():
            got = ec.classify(text)
            self.assertEqual((got.error_class, got.hook), (klass, hook), text)

    def test_user_hook_patterns_find_and_name_hooks_that_leave_no_structure(self):
        import re

        text = "<tool_use_error>Plain refusal from the thing</tool_use_error>"
        self.assertEqual(ec.classify(text).error_class, ec.UNKNOWN)
        got = ec.classify(text, hook_patterns=[re.compile(r"Plain refusal from (the \w+)")])
        self.assertEqual((got.error_class, got.hook, got.basis), (ec.HOOK_BLOCK, "the thing", "text (your --hook-pattern)"))
        # a pattern also names a block that structure already decided
        named = ec.classify("noise: ZZ-gate says no", {"decision": "reject", "source": "hook"}, hook_patterns=[re.compile(r"(ZZ-gate)")])
        self.assertEqual((named.error_class, named.hook, named.basis), (ec.HOOK_BLOCK, "ZZ-gate", "permissionDecision"))

    def test_hook_name_fallbacks_never_use_the_whole_command(self):
        wrapped = ec.classify("PreToolUse:Bash hook error: [pwsh -File /synthetic/hooks/run-demo.ps1]: no", {"decision": "reject", "source": "hook"})
        self.assertEqual(wrapped.hook, "run-demo.ps1")
        anonymous = ec.classify("PreToolUse:Edit hook error: [command hook 3]: no", {"decision": "reject", "source": "hook"})
        self.assertEqual(anonymous.hook, "(unnamed: PreToolUse on Edit)")
        self.assertIsNone(ec.script_name("command hook 7"))

    def test_permission_decision_subtypes(self):
        self.assertEqual(ec.classify("x", {"decision": "reject", "reasonType": "safetyCheck", "source": "config"}).subtype, "safety_check")
        self.assertEqual(ec.classify("x", {"decision": "reject", "source": "user_reject"}).subtype, "user_rejected")

    def test_retry_measurements_separate_siblings_from_reactions(self):
        c = self.by_id()
        # a1 -> a2: a later message, same tool, close variant
        self.assertEqual(c["a1"].after_result.relation, "close_variant")
        self.assertFalse(c["a1"].after_result.same_message)
        self.assertGreaterEqual(c["a1"].after_result.similarity, ss.SIMILARITY_THRESHOLD)
        self.assertAlmostEqual(c["a1"].after_result.gap_s, 1.0, delta=0.3)
        # a2 -> a3: identical
        self.assertEqual(c["a2"].after_result.relation, "identical")
        # a3's next call in file order is its sibling a4 (same message); after the result it is a different tool
        self.assertTrue(c["a3"].next_any.same_message)
        self.assertEqual(c["a3"].next_any.relation, "identical")
        self.assertEqual(c["a3"].after_result.relation, "different")
        self.assertFalse(c["a3"].after_result.same_tool)

    def test_retry_chains(self):
        chains = ss.retry_chains(self.main)
        bash = [ch for ch in chains if ch["tool"] == "Bash"]
        self.assertEqual(len(bash), 1)
        self.assertEqual(bash[0]["attempts"], 3)  # a1, a2, a3
        self.assertEqual(bash[0]["outcome"], "error")

    def test_stop_hook_blocks_and_follow_up_size(self):
        blocks = self.main.stop_hooks
        self.assertEqual(len(blocks), 1)  # the PreToolUse-event attachment is not a Stop block
        self.assertEqual(blocks[0].hook, "stop-gate-demo.ps1")
        self.assertEqual(blocks[0].followup_input_tokens, 100 + 4000 + 50)

    def test_never_offered_calls(self):
        c = self.by_id()
        self.assertTrue(c["a5"].never_offered and c["a5"].offer_checkable)
        self.assertFalse(c["a7"].never_offered)

    def test_streaming_skips_blobs_and_counts_shapes_once(self):
        self.assertEqual(self.main.unreadable_lines, 0)
        broken = self.root / "proj-main" / "broken.jsonl"
        cut_off = '{"type":"user","message":{"content":[{"type":"tool_result" cut off\n'  # half-written last line
        broken.write_text(self.paths["a"].read_text(encoding="utf-8") + cut_off, encoding="utf-8")
        self.assertEqual(ss.scan_session_file(broken).unreadable_lines, 1)

    def test_nothing_private_survives_in_the_summary(self):
        for key in ("a", "sub", "b"):
            scan = ss.scan_session_file(self.paths[key], with_excerpts=False)
            text = repr(scan)
            self.assertNotIn(SECRET, text)
            self.assertNotIn("rm -rf", text)
            for call in scan.calls:
                self.assertIsNone(call._input)
                self.assertIsNone(call.excerpt)

    def test_excerpts_are_redacted_and_only_on_request(self):
        scan = ss.scan_session_file(self.paths["a"], with_excerpts=True)
        c = self.by_id(scan)
        self.assertIn("<n>", c["a3"].excerpt)
        self.assertNotIn("12345", c["a3"].excerpt)

    def test_window_filters_calls_and_stops_reading_a_late_file(self):
        since, until = ss.window_bounds("2026-03-11", "2026-03-11")
        scan = ss.scan_session_file(self.paths["a"], since, until)
        self.assertEqual(scan.calls, [])
        late = ss.scan_session_file(self.paths["a"], None, ss.window_bounds(None, "2026-03-09")[1])
        self.assertEqual(late.calls, [])
        self.assertTrue(any("not read further" in n for n in late.notes))
        inside = ss.scan_session_file(self.paths["b"], *ss.window_bounds("2026-03-11", "2026-03-11"))
        self.assertEqual(len(inside.calls), 2)

    def test_window_bounds_text(self):
        a, b = ss.window_bounds("2026-11-12", "2026-11-18")
        self.assertEqual(b - a, 7 * 86_400 * 10**9)
        self.assertEqual(ss.window_bounds(None, None), (None, None))
        with self.assertRaises(ValueError):
            ss.window_bounds("yesterday", None)
        with self.assertRaises(ValueError):
            ss.window_bounds("2026-11-18", "2026-11-12")

    def test_subagent_files_are_attributed_to_the_parent_by_folder_name(self):
        sub = ss.scan_session_file(self.paths["sub"])
        self.assertTrue(sub.is_subagent_file)
        self.assertEqual(sub.parent_session_id, "sess-aaaa")
        self.assertTrue(sub.parent_file_present)
        self.assertEqual(sub.project, "proj-main")
        self.assertEqual(sub.unit_session, "sess-aaaa")
        scans = ss.scan_session_with_subagents(self.paths["a"])
        self.assertEqual([s.label for s in scans], ["sess-aaaa.jsonl", "subagents/agent-sub1.jsonl"])

    def test_path_walk_finds_sub_agent_files_once_and_filters_by_project(self):
        found = [p.name for p in ss.iter_session_paths([self.root])]
        self.assertEqual(sorted(found), ["agent-sub1.jsonl", "sess-aaaa.jsonl", "sess-bbbb.jsonl", "sess-cccc.jsonl"])
        only = [p.name for p in ss.iter_session_paths([self.paths["a"]])]
        self.assertEqual(sorted(only), ["agent-sub1.jsonl", "sess-aaaa.jsonl"])
        self.assertFalse(list(ss.iter_session_paths([self.root], include_subagents=False))[0:0])
        no_sub = [p.name for p in ss.iter_session_paths([self.root], include_subagents=False)]
        self.assertNotIn("agent-sub1.jsonl", no_sub)
        self.assertTrue(ss.project_matches("proj-main", ["MAIN"], []))
        self.assertFalse(ss.project_matches("proj-main", [], ["main"]))

    def test_repeated_tool_ids_across_files_count_once(self):
        seen = set()
        first = ss.scan_session_file(self.paths["b"], seen_ids=seen)
        again = ss.scan_session_file(self.paths["b"], seen_ids=seen)
        self.assertEqual(len(first.calls), 2)
        self.assertEqual(len(again.calls), 0)
        self.assertEqual(again.duplicate_calls_skipped, 2)

    def test_since_prefilter_skips_unopened_old_files(self):
        far_future = 4_000_000_000 * 10**9
        self.assertEqual(list(ss.iter_session_paths([self.root], since_ns=far_future)), [])

    def test_missing_input_raises(self):
        with self.assertRaises(FileNotFoundError):
            list(ss.iter_session_paths([self.root / "nope"]))

    def test_a_file_with_spaced_json_reads_the_same(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = build_estate(Path(tmp), compact=False)
            spaced = ss.scan_session_file(paths["a"])
        self.assertEqual(set(spaced.offered), set(self.main.offered))
        self.assertEqual([(c.tool_id, c.classification and c.classification.error_class) for c in spaced.calls],
                         [(c.tool_id, c.classification and c.classification.error_class) for c in self.main.calls])
        self.assertEqual(len(spaced.stop_hooks), 1)

    def test_every_record_is_valid_json_in_the_fixture(self):
        for path in self.paths.values():
            for line in path.read_text(encoding="utf-8").splitlines():
                json.loads(line)


if __name__ == "__main__":
    unittest.main()
