# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
import importlib.util
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_public_traces.py"
SPEC = importlib.util.spec_from_file_location("check_public_traces", SCRIPT)
public_check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(public_check)


def payload(trace_id, scope):
    return {"resourceSpans": [{scope: [{"spans": [{"traceId": trace_id}]}]}]}


class PublicEvidenceChecks(unittest.TestCase):
    def test_extracts_unmodified_json_from_public_issue_markdown_forms(self):
        for i, (formatting, scope) in enumerate((
            ("OpenTelemetry json:\n```json\n{}\n```", "scopeSpans"),
            ("* Payload:\n`{}`\n* Response:\n`200 OK`", "instrumentationLibrarySpans"),
        )):
            with self.subTest(scope=scope):
                repo, issue, _, target = public_check.CASES[i]
                unrelated = json.dumps(payload("unrelated", scope))
                raw = json.dumps(payload(target, scope), indent=2)
                body = f"Earlier example: `{unrelated}`\n" + formatting.format(raw)
                response = io.BytesIO(json.dumps({"body": body}).encode())
                with patch.object(public_check, "urlopen", return_value=response) as fetch:
                    self.assertEqual(public_check.github_export(repo, issue, target), raw.encode())
                request = fetch.call_args.args[0]
                self.assertEqual(request.full_url, f"https://api.github.com/repos/{repo}/issues/{issue}")
                self.assertFalse(request.has_header("Authorization"))

    def test_expected_id_in_prose_or_different_field_cannot_select_export(self):
        target = public_check.CASES[0][3]
        other = payload("different", "scopeSpans")
        other["comment"] = target
        with self.assertRaisesRegex(ValueError, "no OTLP export"):
            public_check.extract_export(f"{target}\n{json.dumps(other)}", target)

    def test_invalid_structures_and_incomplete_json_are_skipped(self):
        raw = json.dumps(payload("wanted", "scopeSpans"))
        bad = '{"resourceSpans":42}\n{"resourceSpans": [}\n{"resourceSpans":[null,{"scopeSpans":{}}]}'
        self.assertEqual(public_check.extract_export(bad + "\n" + raw, "wanted"), raw.encode())


class PublicCheckFailsCleanly(unittest.TestCase):
    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with patch("sys.stdout", out), patch("sys.stderr", err):
            code = public_check.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_a_dead_source_fails_by_name_and_the_other_is_still_checked(self):
        from urllib.error import HTTPError

        saved = Path(__file__).resolve().parents[1] / "examples" / "public-evidence"
        good = json.loads((saved / "signoz-3684.json").read_text(encoding="utf-8"))
        real = public_check.check_source

        def fake(case, from_dir, stage):
            if case[1] == 5804:
                raise public_check.CheckError("the issue could not be fetched (HTTP 404); it may have been moved, deleted or made private")
            return real(case, saved, stage)

        with patch.object(public_check, "check_source", side_effect=fake):
            code, out, err = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("FAILED: GitHub issue microsoft/agent-framework#5804", err)
        self.assertIn("HTTP 404", err)
        self.assertIn("1 of 2 sources failed", err)
        self.assertIn("SigNoz/signoz#3684", out)
        self.assertIn("trace_id", good)

    def test_an_http_error_is_named_not_hidden(self):
        from urllib.error import HTTPError

        error = HTTPError("https://api.github.com/x", 404, "Not Found", {}, None)
        with patch.object(public_check, "urlopen", side_effect=error):
            with self.assertRaisesRegex(public_check.CheckError, r"HTTP 404"):
                public_check.check_source(public_check.CASES[0], None, None)

    def test_saved_reports_in_from_dir_are_checked_offline(self):
        saved = Path(__file__).resolve().parents[1] / "examples" / "public-evidence"
        code, out, err = self.run_main("--from-dir", str(saved))
        self.assertEqual((code, err), (0, ""))
        self.assertIn("microsoft/agent-framework#5804", out)
        self.assertIn("SigNoz/signoz#3684", out)

    def test_a_missing_file_fails_by_name(self):
        import tempfile

        with tempfile.TemporaryDirectory() as empty:
            code, out, err = self.run_main("--from-dir", empty)
        self.assertEqual(code, 1)
        self.assertIn("FAILED: aspire-5804.json", err)
        self.assertIn("2 of 2 sources failed", err)
