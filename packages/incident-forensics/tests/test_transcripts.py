# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Agent transcripts as direct input to list and analyze."""
import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory

from incident_forensics.cli import main
from trace_fixtures import codex_records, otel_lines, write_jsonl, write_session


def run_cli(*args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(list(args))
    return code, out.getvalue(), err.getvalue()


class TranscriptTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.session = write_session(self.root / "in")

    def analyze(self, path, *extra):
        out = self.root / f"report{len(list(self.root.glob('report*')))}"
        code, stdout, stderr = run_cli("analyze", str(path), "--out", str(out), *extra)
        self.assertEqual(code, 0, stderr)
        return json.loads((out / "evidence.json").read_text(encoding="utf-8")), stdout, out

    def test_session_timeline_has_real_tool_names_and_flags_the_failed_tool(self):
        report, stdout, out = self.analyze(self.session)
        ops = [row["operation"] for row in report["timeline"]]
        self.assertEqual(ops.count("Bash"), 3)
        self.assertEqual(ops.count("Read"), 1)
        self.assertIn("synthetic-model-a", ops)
        self.assertTrue(report["labels_included"])
        errors = [row for row in report["timeline"] if row["status"] == "ERROR"]
        self.assertEqual(len(errors), 1)
        # Transcripts now get grouped findings (class and tool), not one span_error per failed span.
        self.assertTrue(any(f["code"] == "tool_errors" for f in report["findings"]))
        self.assertFalse(any(f["code"] == "span_error" for f in report["findings"]))
        self.assertEqual({row["category"] for row in report["timeline"] if row["operation"] == "Bash"}, {"tool"})

    def test_every_span_names_its_transcript_line(self):
        report, _, _ = self.analyze(self.session)
        sources = {row["operation"]: row["source"] for row in report["timeline"] if row["operation"] == "Read"}
        self.assertEqual(sources["Read"], "subagents/agent-A1.jsonl:2,3")
        failed = next(row for row in report["timeline"] if row["status"] == "ERROR")
        self.assertTrue(failed["source"].endswith(".jsonl:6,7"))

    def test_hide_labels_returns_to_the_default_aliases(self):
        report, _, out = self.analyze(self.session, "--hide-labels")
        self.assertFalse(report["labels_included"])
        text = (out / "evidence.json").read_text(encoding="utf-8") + (out / "report.html").read_text(encoding="utf-8")
        self.assertNotIn("Bash", text)

    def test_list_shows_one_trace_for_a_session(self):
        code, stdout, _ = run_cli("list", str(self.session))
        self.assertEqual(code, 0)
        rows = [line for line in stdout.splitlines()[1:] if line.strip()]
        self.assertEqual(len(rows), 1)
        self.assertIn("1", rows[0].split()[-3])  # one error status

    def test_claude_code_otel_export_and_codex_rollout(self):
        otel = self.root / "t.jsonl"
        otel.write_text("\n".join(otel_lines()) + "\n", encoding="utf-8")
        report, _, _ = self.analyze(otel)
        self.assertEqual([r["operation"] for r in report["timeline"]].count("Bash"), 2)
        rollout = self.root / "rollout.jsonl"
        write_jsonl(rollout, codex_records())
        report, _, _ = self.analyze(rollout)
        self.assertEqual({r["operation"] for r in report["timeline"]} - {"agent.run"},
                         {"exec", "read_file", "synthetic-model-c"})

    def test_wrong_forced_format_is_a_plain_error_naming_what_was_found(self):
        code, _, stderr = run_cli("analyze", str(self.session), "--input-format", "codex",
                                  "--out", str(self.root / "x"))
        self.assertEqual(code, 2)
        self.assertIn("detected: claude-code-session; version field seen: 2.1.295", stderr)

    def test_ordinary_otlp_input_still_works(self):
        sample = Path(__file__).resolve().parents[1] / "examples/upstream/otel-proto-trace.json"
        code, _, _ = run_cli("analyze", str(sample), "--out", str(self.root / "plain"))
        self.assertEqual(code, 0)


if __name__ == "__main__":
    unittest.main()
