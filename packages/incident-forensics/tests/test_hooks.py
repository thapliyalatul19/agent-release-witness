# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Hook cost and health, dead matchers and guard compliance in ``survey`` and ``analyze``, on synthetic sessions."""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from hook_synth import BLOCK_TEXT, SECRET, HookSession
from incident_forensics.cli import main
from incident_forensics.hooks_report import matcher_matches, pctl, read_hooks_config
from incident_forensics.survey import build_survey
from session_synth import HOOK_DECISION

PWSH = "pwsh -NoProfile -File C:\\synthetic\\hooks\\"


def run_cli(*args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(list(args))
    return code, out.getvalue(), err.getvalue()


def build_hook_estate(root):
    s = HookSession("sess-h1", entry="cli", day="2026-03-10")
    s.shape(["Bash", "Edit"])
    for i in range(4):
        tid = f"b{i}"
        s.call([(tid, "Bash", {"command": f"echo {i}"})])
        s.hook_ok("PreToolUse", "Bash", PWSH + "pre-demo.ps1 --token " + SECRET, 1300 + 100 * i, tool_use_id=tid)
        s.hook_ok("PreToolUse", "Bash", "command hook 2", 200, tool_use_id=tid)
        s.result(tid, None)
        if i < 3:
            s.hook_ok("PostToolUse", "Bash", PWSH + "post-fast.ps1", 100, tool_use_id=tid)
    s.call([("g1", "Bash", {"command": "cat /synthetic/big.log"})])
    s.hook_ok("PreToolUse", "Bash", PWSH + "guard-demo.ps1", 300, tool_use_id="g1")
    s.result("g1", BLOCK_TEXT, HOOK_DECISION)
    s.call([("g2", "Bash", {"command": "cat /synthetic/big.log"})])
    s.hook_ok("PreToolUse", "Bash", PWSH + "guard-demo.ps1", 300, tool_use_id="g2")
    s.result("g2", BLOCK_TEXT, HOOK_DECISION)
    s.call([("g3", "Bash", {"command": "head -n 20 /synthetic/big.log"})])
    s.result("g3", None)
    s.hook_cancelled("SessionStart", "startup", PWSH + "slow-start.ps1", 12000, timed_out=True, timeout_ms=10000)
    s.hook_cancelled("SessionStart", "startup", PWSH + "slow-start.ps1", 8000, timed_out=True, timeout_ms=10000)
    for _ in range(2):
        s.hook_error("PreToolUse", "Bash", PWSH + "launcher.ps1", 126, f"exit 126 {SECRET}")
    for n in (5, 6, 7):
        s.hook_error("Stop", None, PWSH + "crash-repeat.ps1", 1,
                     f"Failed with non-blocking status code: crash-repeat.ps1: Cannot convert null at C:\\synthetic\\x.ps1 line {n}")
    s.hook_error("UserPromptSubmit", None, PWSH + "odd.ps1", 2, "weird")
    for _ in range(2):
        s.stop_summary([(PWSH + "stop-demo.ps1", 900), ("command hook 2", 400), (PWSH + "stop-gate.ps1", None)])
    s.stop_block(command=PWSH + "stop-gate.ps1")
    s.text()
    return s.write(Path(root) / "proj-hooks" / "sess-h1.jsonl")


CONFIG = {"hooks": {
    "PreToolUse": [
        {"matcher": "Bash", "hooks": [{"type": "command", "command": PWSH + "pre-demo.ps1 --token " + SECRET, "timeout": 5}]},
        {"matcher": "NoSuchTool|OtherMissing", "hooks": [{"type": "command", "command": PWSH + "dead-matcher.ps1"}]},
        {"matcher": "Edit|Write", "hooks": [{"type": "command", "command": PWSH + "never-ran.ps1"}]},
        {"matcher": "", "hooks": [{"type": "command", "command": PWSH + "guard-demo.ps1"}]},
    ],
    "SessionStart": [{"matcher": "startup|resume", "hooks": [{"type": "command", "command": PWSH + "slow-start.ps1"}]}],
    "Stop": [{"hooks": [{"type": "command", "command": PWSH + "stop-demo.ps1"}]}],
}}


class HookSurveyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls._tmp.name)
        cls.path = build_hook_estate(cls.root / "in")
        cls.cfg = cls.root / "settings.json"
        cls.cfg.write_text(json.dumps(CONFIG), encoding="utf-8")
        cls.survey = build_survey([cls.root / "in"], hooks_config=read_hooks_config(CONFIG))
        cls.hooks = cls.survey["hooks"]
        cls.rows = {(r["hook"], r["event"]): r for r in cls.hooks["by_hook"]}

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_per_hook_runs_and_durations(self):
        r = self.rows[("pre-demo.ps1", "PreToolUse")]
        self.assertEqual((r["runs"], r["median_s"], r["p95_s"], r["max_s"], r["total_s"]), (4, 1.45, 1.6, 1.6, 5.8))
        self.assertEqual(self.rows[("post-fast.ps1", "PostToolUse")]["runs"], 3)

    def test_stop_runs_come_from_the_summary_once(self):
        r = self.rows[("stop-demo.ps1", "Stop")]
        self.assertEqual(r["runs"], 2)
        gate = self.rows[("stop-gate.ps1", "Stop")]
        self.assertEqual((gate["runs"], gate["runs_without_duration"], gate["blocks"]), (2, 2, 1))

    def test_positional_hooks_are_grouped_by_event_and_tool_never_guessed(self):
        self.assertEqual(self.rows[("(unnamed: PreToolUse on Bash)", "PreToolUse")]["runs"], 4)
        self.assertEqual(self.rows[("(unnamed: Stop)", "Stop")]["runs"], 2)
        h = self.hooks
        self.assertEqual((h["runs_total"], h["runs_unnamed"]), (24, 6))
        self.assertAlmostEqual(h["runs_unnamed_share"], 0.25)

    def test_cancelled_runs_and_time_lost(self):
        r = self.rows[("slow-start.ps1", "SessionStart")]
        self.assertEqual((r["cancelled"], r["cancelled_timed_out"], r["cancelled_seconds"]), (2, 2, 20.0))
        ev = {e["event"]: e for e in self.hooks["by_event"]}
        self.assertEqual((ev["SessionStart"]["cancelled"], ev["SessionStart"]["cancelled_seconds"]), (2, 20.0))
        self.assertTrue(any(f["code"] == "cancelled_hooks" and "20 s" in f["detail"] for f in self.hooks["findings"]))

    def test_crash_classes_and_a_repeated_error(self):
        self.assertEqual(self.rows[("launcher.ps1", "PreToolUse")]["crash_classes"], {"launch_failure": 2})
        rep = self.rows[("crash-repeat.ps1", "Stop")]
        self.assertEqual(rep["crash_classes"], {"script_exception": 3})
        self.assertEqual(rep["repeated_crash"], [{"exit_code": 1, "class": "script_exception", "times": 3}])
        self.assertEqual(self.rows[("odd.ps1", "UserPromptSubmit")]["crash_classes"], {"other": 1})
        self.assertTrue(any(f["code"] == "repeated_crash" and f["hook"] == "crash-repeat.ps1" for f in self.hooks["findings"]))
        self.assertEqual(sum(r["crashes"] for r in self.hooks["by_hook"]), 6)

    def test_slow_per_call_hook_follows_the_threshold(self):
        slow = [f for f in self.hooks["findings"] if f["code"] == "slow_per_call_hook"]
        self.assertEqual([f["hook"] for f in slow], ["pre-demo.ps1"])
        none = build_survey([self.root / "in"], hook_median_s=2.0)["hooks"]
        self.assertEqual([f for f in none["findings"] if f["code"] == "slow_per_call_hook"], [])

    def test_hook_time_against_tool_time_and_the_join(self):
        h = self.hooks
        self.assertEqual(h["tool_seconds"]["calls_timed"], 7)
        self.assertEqual(h["tool_seconds"]["calls_over_cap"], 0)
        self.assertGreater(h["per_call_hook_seconds_over_tool_seconds"], 1)  # synthetic hooks outlast their 0.5 s calls: parallel evidence below
        j = h["join"]
        self.assertEqual((j["pretool_runs_with_tool_use_id"], j["matched_to_a_scanned_call"]), (12, 10))  # the two launcher crashes carry an id no call has
        self.assertEqual((j["calls_with_two_or_more_pretool_hooks"], j["of_which_summed_hook_time_exceeds_call_time"]), (4, 4))
        bash = {r["tool"]: r for r in h["per_call_pretool"]}["Bash"]
        self.assertEqual(bash["calls"], 6)

    def test_policy_blocks_join_the_hook_that_ran(self):
        r = self.rows[("guard-demo.ps1", "PreToolUse")]
        self.assertEqual((r["runs"], r["blocks"]), (2, 2))

    def test_guard_compliance(self):
        g = self.survey["guard_compliance"]["overall"]
        self.assertEqual((g["blocks"], g["verbatim"], g["narrowed"], g["followed_guard"]), (2, 1, 1, 1))
        self.assertEqual(g["verbatim_as_the_next_call"], 1)
        by = {d["name"]: d for d in self.survey["guard_compliance"]["by_hook"]}
        self.assertEqual(by["guard-demo"]["blocks"], 2)

    def test_dead_matchers_and_hooks_that_never_ran(self):
        c = self.hooks["config"]
        rows = {(e["event"], e["script"]): e for e in c["rows"]}
        self.assertEqual(c["entries"], 6)
        self.assertEqual(c["dead_matchers"], 1)
        self.assertIn("names no tool", rows[("PreToolUse", "dead-matcher.ps1")]["finding"])
        self.assertEqual(rows[("PreToolUse", "pre-demo.ps1")]["finding"], "")
        self.assertEqual(rows[("PreToolUse", "guard-demo.ps1")]["tools_matched"], 2)  # an empty matcher matches every tool
        self.assertIsNone(rows[("SessionStart", "slow-start.ps1")]["tools_matched"], "a SessionStart matcher is not a tool name")
        self.assertEqual(rows[("SessionStart", "slow-start.ps1")]["finding"], "")
        self.assertIn("position", rows[("PreToolUse", "never-ran.ps1")]["finding"])
        self.assertEqual(c["no_named_runs"], 2)

    def test_matcher_rules(self):
        self.assertTrue(matcher_matches("", "Anything") and matcher_matches("*", "Anything") and matcher_matches(None, "x"))
        self.assertTrue(matcher_matches("Edit|Write", "Write") and not matcher_matches("Edit|Write", "Read"))
        self.assertTrue(matcher_matches("mcp__srv__.*", "mcp__srv__tool") and not matcher_matches("mcp__srv__.*", "Bash"))
        self.assertTrue(matcher_matches("(unclosed", "(unclosed"))

    def test_percentile_is_nearest_rank(self):
        self.assertEqual(pctl([1, 2, 3, 4], 95), 4)
        self.assertEqual(pctl([1, 2, 3, 4], 50), 2)
        self.assertIsNone(pctl([], 95))

    def test_config_reader_accepts_both_shapes_and_keeps_no_command_line(self):
        a = read_hooks_config(CONFIG)
        b = read_hooks_config(CONFIG["hooks"])
        self.assertEqual(a, b)
        self.assertNotIn(SECRET, json.dumps(a))
        with self.assertRaises(ValueError):
            read_hooks_config(["not", "an", "object"])


class HookCliTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls._tmp.name)
        cls.path = build_hook_estate(cls.root / "in")
        cls.cfg = cls.root / "settings.json"
        cls.cfg.write_text(json.dumps(CONFIG), encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_survey_writes_every_format_without_private_text(self):
        out = self.root / "out"
        code, text, err = run_cli("survey", str(self.root / "in"), "--hooks-config", str(self.cfg), "--json", str(out / "s.json"),
                                  "--md", str(out / "s.md"), "--html", str(out / "s.html"))
        self.assertEqual(code, 0, err)
        blobs = {"text": text, "json": (out / "s.json").read_text(encoding="utf-8"), "md": (out / "s.md").read_text(encoding="utf-8"),
                 "html": (out / "s.html").read_text(encoding="utf-8")}
        for kind, blob in blobs.items():
            self.assertNotIn(SECRET, blob, kind)
            self.assertNotIn("C:\\synthetic", blob, kind)
            self.assertNotIn("Cannot convert null", blob, kind)
            self.assertNotIn("-NoProfile", blob, kind)
            self.assertIn("pre-demo.ps1", blob, kind)
        self.assertIn("Hook cost and health", text)
        self.assertIn("Guard compliance after a hook block", text)
        self.assertIn("Configured hooks: dead matchers and hooks that never ran", text)
        self.assertIn("that is the guard working", text)
        self.assertIn("Durations are raw", text)
        self.assertNotIn("waste", text.lower())

    def test_flags_and_errors(self):
        code, text, _ = run_cli("survey", str(self.root / "in"), "--hook-median-s", "5")
        self.assertEqual(code, 0)
        self.assertNotIn("Finding: pre-demo.ps1 (PreToolUse) ran", text)
        bad = self.root / "bad.json"
        bad.write_text("{nope", encoding="utf-8")
        code, _, err = run_cli("survey", str(self.root / "in"), "--hooks-config", str(bad))
        self.assertEqual(code, 2)
        self.assertIn("--hooks-config is not valid JSON", err)
        code, _, err = run_cli("survey", str(self.root / "in"), "--hooks-config", str(self.root / "missing.json"))
        self.assertEqual(code, 2)
        self.assertIn("could not be read", err)

    def test_analyze_gets_a_compact_hook_finding_and_guard_wording(self):
        out = self.root / "report"
        code, text, err = run_cli("analyze", str(self.path), "--out", str(out))
        self.assertEqual(code, 0, err)
        report = json.loads((out / "evidence.json").read_text(encoding="utf-8"))
        health = [f for f in report["findings"] if f["code"] == "hook_health"]
        self.assertEqual(len(health), 1)
        self.assertIn("2 cancelled, 20 s lost", health[0]["detail"])
        self.assertIn("pre-demo.ps1", health[0]["detail"])
        blocks = [f for f in report["findings"] if f["code"] == "tool_errors" and f["error_class"] == "hook_block"]
        self.assertIn("followed the guard", blocks[0]["detail"])
        blob = json.dumps(report) + (out / "report.html").read_text(encoding="utf-8")
        self.assertNotIn(SECRET, blob)
        self.assertNotIn("C:\\synthetic", blob)

    def test_a_session_without_timed_hooks_gets_no_hook_finding(self):
        s = HookSession("sess-plain")
        s.call([("k1", "Bash", {"command": "ls"})])
        s.result("k1", None)
        path = s.write(self.root / "plain" / "sess-plain.jsonl")
        out = self.root / "plain-report"
        code, _, _ = run_cli("analyze", str(path), "--out", str(out))
        self.assertEqual(code, 0)
        report = json.loads((out / "evidence.json").read_text(encoding="utf-8"))
        self.assertEqual([f for f in report["findings"] if f["code"] == "hook_health"], [])

    def test_no_hook_records_says_so(self):
        s = HookSession("sess-nohooks")
        s.call([("k1", "Bash", {"command": "ls"})])
        s.result("k1", None)
        s.write(self.root / "nohooks" / "sess-nohooks.jsonl")
        code, text, _ = run_cli("survey", str(self.root / "nohooks"))
        self.assertEqual(code, 0)
        self.assertIn("No hook run is recorded", text)
        self.assertIn("No hook block with a recorded result", text)



class ReadmeHookExamplesAreRealTests(unittest.TestCase):
    def test_readme_hook_examples_match_the_real_output(self):
        readme = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8").replace("\r\n", "\n")
        shown = [b.split("```")[0] for b in readme.split("```text\n")[1:]]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            build_hook_estate(root / "projects")
            cfg = root / "settings.json"
            cfg.write_text(json.dumps(CONFIG), encoding="utf-8")
            code, text, _ = run_cli("survey", str(root / "projects"), "--hooks-config", str(cfg))
        self.assertEqual(code, 0)
        for start in ("Guard compliance after a hook block", "  event             runs", "Configured hooks: dead matchers"):
            example = [b for b in shown if b.startswith(start)]
            self.assertEqual(len(example), 1, f"the {start.strip()!r} example in the README is missing")
            for part in example[0].strip("\n").split("\n\n"):
                self.assertIn(part, text, f"the {start.strip()!r} example in the README is stale")


if __name__ == "__main__":
    unittest.main()
