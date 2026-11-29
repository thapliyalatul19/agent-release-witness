# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""``survey`` over many sessions and grouped ``analyze`` findings for one session, on synthetic transcripts."""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from incident_forensics.cli import main
from incident_forensics.survey import build_survey
from session_synth import SECRET, Session, build_estate


def run_cli(*args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(list(args))
    return code, out.getvalue(), err.getvalue()


class SurveyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls._tmp.name)
        cls.paths = build_estate(cls.root / "in")
        cls.survey = build_survey([cls.root / "in"], min_calls=2)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_counts_and_classes(self):
        s = self.survey
        self.assertEqual(s["files"]["main"], 3)
        self.assertEqual(s["files"]["subagent"], 1)
        self.assertEqual(s["calls"], {"total": 13, "main": 11, "subagent": 2})
        by = s["errors"]["by_class"]
        self.assertEqual(by["hook_block"], 1)
        self.assertEqual(by["permission_denied"], 1)
        self.assertEqual(by["user_interrupt"], 2)
        self.assertEqual(by["harness_rule"], 1)
        self.assertEqual(by["tool_failure"], 3)
        self.assertEqual(by["unknown"], 1)
        self.assertEqual(s["errors"]["total"], 9)
        self.assertAlmostEqual(s["errors"]["unknown_share"], 1 / 9)

    def test_main_and_subagents_are_split(self):
        s = self.survey["errors"]
        self.assertEqual(s["subagent_by_class"], {"user_interrupt": 1})
        self.assertEqual(s["main_by_class"]["hook_block"], 1)

    def test_retry_table_separates_reactions_from_siblings(self):
        after = self.survey["retries_after_result"]["permission_denied"]
        self.assertEqual((after["with_a_next_call"], after["identical"]), (1, 1))
        hook = self.survey["retries_after_result"]["hook_block"]
        self.assertEqual(hook["close_variant"], 1)
        nxt = self.survey["retries_next_call_in_file_order_all"]
        self.assertGreaterEqual(nxt["next_call_in_same_message"], 1)
        self.assertEqual(self.survey["similarity_threshold"], 0.8)

    def test_hooks_stop_hooks_and_never_offered(self):
        s = self.survey
        self.assertEqual(s["blocking_hooks"]["named"], [{"hook": "guard-demo", "count": 1}])
        stop = s["stop_hook_blocks"]
        self.assertEqual((stop["blocks"], stop["main"], stop["follow_up_input_side_tokens_total"]), (1, 1, 4150))
        self.assertEqual(s["never_offered_calls"]["top"], [{"tool": "NoSuchTool", "calls": 1}])

    def test_rankings_honour_the_minimum_calls_floor(self):
        rate = self.survey["tools_by_error_rate"]
        self.assertTrue(all(row["calls"] >= 2 for row in rate))
        high = build_survey([self.root / "in"], min_calls=100)
        self.assertEqual(high["tools_by_error_rate"], [])
        self.assertTrue(high["tools_by_error_count"])

    def test_filters(self):
        only = build_survey([self.root / "in"], projects=["worker"])
        self.assertEqual(only["files"]["main"], 2)
        self.assertEqual(only["files"]["skipped_by_project"], 2)
        less = build_survey([self.root / "in"], exclude_projects=["worker"])
        self.assertEqual(less["files"]["main"], 1)
        day = build_survey([self.root / "in"], since="2026-03-11", until="2026-03-11")
        self.assertEqual(day["calls"]["total"], 2)
        nosub = build_survey([self.root / "in"], include_subagents=False)
        self.assertEqual(nosub["calls"]["subagent"], 0)
        self.assertFalse(nosub["subagents_included"])

    def test_cli_text_json_md_html_and_privacy(self):
        out = self.root / "out"
        code, text, err = run_cli("survey", str(self.root / "in"), "--json", str(out / "s.json"), "--md", str(out / "s.md"),
                                  "--html", str(out / "s.html"))
        self.assertEqual(code, 0, err)
        self.assertIn("Errored calls by class", text)
        self.assertIn("blocked by a hook", text)
        self.assertIn("4 files read (3 session files, 1 sub-agent file)", text)
        self.assertEqual(json.loads((out / "s.json").read_text(encoding="utf-8"))["schema_version"], "1.0")
        for name in ("s.md", "s.html"):
            self.assertIn("Errored calls by class", (out / name).read_text(encoding="utf-8"))
        everything = text + "".join((out / n).read_text(encoding="utf-8") for n in ("s.json", "s.md", "s.html"))
        for private in (SECRET, "rm -rf", "something failed", "nobody has a rule"):
            self.assertNotIn(private, everything)

    def test_excerpts_only_when_asked_and_redacted(self):
        code, text, _ = run_cli("survey", str(self.root / "in"), "--include-excerpts")
        self.assertEqual(code, 0)
        self.assertIn("Redacted excerpts", text)
        self.assertNotIn("12345", text)
        self.assertIn("<n>", text)
        self.assertNotIn(SECRET, text)

    def test_hook_pattern_flag_and_bad_regex(self):
        code, text, _ = run_cli("survey", str(self.root / "in"), "--hook-pattern", r"(never-matches-anything)")
        self.assertEqual(code, 0)
        code, _, err = run_cli("survey", str(self.root / "in"), "--hook-pattern", "(")
        self.assertEqual(code, 2)
        self.assertIn("--hook-pattern is not a valid regular expression", err)

    def test_bad_input_is_a_plain_error(self):
        code, _, err = run_cli("survey", str(self.root / "missing"))
        self.assertEqual(code, 2)
        self.assertIn("unavailable", err)
        code, _, err = run_cli("survey", str(self.root / "in"), "--since", "soon")
        self.assertEqual(code, 2)
        self.assertIn("Not a valid date", err)


class GroupedAnalyzeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.paths = build_estate(self.root / "in")

    def analyze(self, path, *extra):
        out = self.root / f"report{len(list(self.root.glob('report*')))}"
        code, stdout, stderr = run_cli("analyze", str(path), "--out", str(out), *extra)
        self.assertEqual(code, 0, stderr)
        return json.loads((out / "evidence.json").read_text(encoding="utf-8")), stdout, out

    def test_findings_are_grouped_specific_and_worded_for_a_transcript(self):
        report, stdout, out = self.analyze(self.paths["a"])
        codes = [f["code"] for f in report["findings"]]
        self.assertNotIn("span_error", codes)
        errors = [f for f in report["findings"] if f["code"] == "tool_errors"]
        bash = {f["error_class"]: f for f in errors if f["tool"] == "Bash"}
        self.assertEqual(bash["tool_failure"]["count"], 2)
        self.assertEqual(bash["hook_block"]["count"], 1)
        self.assertIn("guard-demo", bash["hook_block"]["detail"])
        self.assertTrue(bash["tool_failure"]["first_ref"].startswith("sess-aaaa.jsonl:"))
        self.assertEqual(len({f["detail"] for f in errors}), len(errors))  # no repeated sentence
        self.assertEqual([f["tool"] for f in report["findings"] if f["code"] == "retry_chain"], ["Bash"])
        self.assertIn("1 retry chain", next(f for f in report["findings"] if f["code"] == "retry_chain")["title"])
        self.assertTrue(any(f["code"] == "stop_hook_block" for f in report["findings"]))
        self.assertTrue(any(f["code"] == "unoffered_tool_call" and f["tool"] == "NoSuchTool" for f in report["findings"]))
        for f in errors:
            self.assertTrue(f["span_ids"])
        self.assertTrue((out / "report.html").read_text(encoding="utf-8").count("Errored calls by tool and class"))

    def test_summary_line_says_when_subagent_files_are_included(self):
        report, stdout, _ = self.analyze(self.paths["a"])
        self.assertIn("(the session file plus 1 sub-agent file)", stdout)
        self.assertIn("errored", stdout.splitlines()[0])
        self.assertEqual(report["transcript"]["summary"]["subagent_files"], 1)
        _, stdout_b, _ = self.analyze(self.paths["b"])
        self.assertIn("the session file only (no sub-agent files)", stdout_b)

    def test_hide_labels_aliases_tool_and_hook_free_text(self):
        report, _, out = self.analyze(self.paths["a"], "--hide-labels")
        blob = json.dumps(report) + (out / "report.html").read_text(encoding="utf-8")
        for name in ("Bash", "NoSuchTool", "mcp__srvone"):
            self.assertNotIn(name, blob)
        self.assertIn("tool-1", blob)

    def test_privacy_in_the_report(self):
        report, _, out = self.analyze(self.paths["a"])
        blob = json.dumps(report) + (out / "report.html").read_text(encoding="utf-8")
        for private in (SECRET, "rm -rf", "something failed"):
            self.assertNotIn(private, blob)

    def test_a_clean_session_says_so(self):
        s = Session("sess-clean")
        s.call([("k1", "Bash", {"command": "ls"})])
        s.result("k1", None)
        path = s.write(self.root / "clean" / "sess-clean.jsonl")
        report, stdout, _ = self.analyze(path)
        self.assertIn("No tool call errored in 1 tool call", stdout)
        self.assertEqual([f for f in report["findings"] if f["code"] == "tool_errors"], [])


if __name__ == "__main__":
    unittest.main()


class ReadmeOutputIsRealTests(unittest.TestCase):
    """The README shows output from synthetic sessions. Run the same commands and compare."""

    def test_readme_examples_match_the_real_output(self):
        readme = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8").replace("\r\n", "\n")
        blocks = [b for b in readme.split("```text\n")[1:]]
        shown = {b.split("```")[0] for b in blocks}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = build_estate(root / "projects")
            code, survey, _ = run_cli("survey", str(root / "projects"), "--since", "2026-03-10", "--until", "2026-03-12")
            self.assertEqual(code, 0)
            code, analyzed, _ = run_cli("analyze", str(paths["a"]), "--out", str(root / "report"))
            self.assertEqual(code, 0)
        first_two = "\n".join(analyzed.splitlines()[:2])
        self.assertTrue(any(block.startswith(first_two) for block in shown), "the analyze example in the README is stale")
        excerpts = [b for b in shown if b.startswith("Errored calls by class")]
        self.assertEqual(len(excerpts), 1, "the survey example in the README is missing")
        for part in excerpts[0].split("\n\n"):
            self.assertIn(part.strip("\n"), survey, "the survey example in the README is stale")

    def test_rejected_calls_doc_lists_every_text_pattern(self):
        from agent_release_witness.traces.error_classes import TEXT_PATTERNS

        doc = (Path(__file__).resolve().parents[1] / "docs" / "rejected-calls.md").read_text(encoding="utf-8").replace("\r\n", "\n")

        def flat(value):
            if isinstance(value, dict):
                for item in value.values():
                    yield from flat(item)
            elif isinstance(value, list):
                for item in value:
                    yield from flat(item)
            else:
                yield value
        for pattern in flat(TEXT_PATTERNS):
            self.assertIn(pattern.replace("|", "\|"), doc, f"pattern missing from docs/rejected-calls.md: {pattern}")


class SurveyProgressTests(unittest.TestCase):
    def test_stderr_progress_and_stdout_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = build_estate(root / "in")
            code, out, err = run_cli("survey", str(root / "in"))
            self.assertEqual(code, 0)
            self.assertIn(f"survey: found {len(paths)} file(s) to read", err)
            self.assertIn("files", err.splitlines()[-1])
            self.assertTrue(err.splitlines()[-1].startswith("survey: read "))
            self.assertNotIn("survey: ", out)
            from unittest import mock
            with mock.patch("incident_forensics.cli.survey_progress",
                            return_value=(lambda n: None, lambda d: None, lambda: None)):
                _, quiet_out, quiet_err = run_cli("survey", str(root / "in"))
            self.assertEqual(quiet_err, "")
            self.assertEqual(out, quiet_out)

    def test_throttle_uses_ten_seconds(self):
        from unittest import mock
        from incident_forensics import cli
        clock = [100.0]
        err = io.StringIO()
        with mock.patch("time.monotonic", lambda: clock[0]), redirect_stderr(err):
            on_count, progress, finish = cli.survey_progress()
            on_count(50)
            clock[0] += 9.9
            progress(5)
            self.assertEqual(err.getvalue().count("survey: read"), 0)
            clock[0] += 0.2
            progress(6)
            self.assertEqual(err.getvalue().count("survey: read 6 of 50"), 1)
            clock[0] += 3
            progress(7)
            self.assertEqual(err.getvalue().count("survey: read"), 1)
            finish()
            self.assertIn("survey: read 50 of 50 files", err.getvalue())
