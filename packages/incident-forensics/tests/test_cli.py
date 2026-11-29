# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from html.parser import HTMLParser
from pathlib import Path
from tempfile import TemporaryDirectory

from incident_forensics.cli import main

SAMPLE = Path(__file__).resolve().parents[1] / "examples/upstream/otel-proto-trace.json"


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = set()
        self.refs = []
        self.active_tags = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if "id" in attrs:
            self.ids.add(attrs["id"])
        if tag == "a":
            self.refs.append(attrs["href"])
        if tag in {"script", "img", "iframe", "form", "link", "object"}:
            self.active_tags.append(tag)


class CLITests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / "report"
        self.data = json.loads(SAMPLE.read_text(encoding="utf-8"))
        self.input = self.root / "input.json"

    def run_cli(self, *args):
        output, error = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(error):
            code = main([str(x) for x in args])
        return code, output.getvalue(), error.getvalue()

    def test_demo_outputs_and_evidence_links(self):
        code, log, _ = self.run_cli("demo", "--out", self.out)
        self.assertEqual(code, 0)
        expected = {"duplicate": ("multiple_records_observed", 2),
                    "client-only": ("unconfirmed", 0), "fixed": ("one_record_observed", 1)}
        for case, verdict in expected.items():
            case_dir = self.out / case
            report = json.loads((case_dir / "evidence.json").read_text(encoding="utf-8"))
            op, = report["operations"]
            self.assertEqual((op["outcome"], op["receipt_count"]), verdict)
            links = Links()
            links.feed((case_dir / "report.html").read_text(encoding="utf-8"))
            self.assertTrue(links.refs)
            self.assertTrue(all(ref.startswith("#") and ref[1:] in links.ids for ref in links.refs))
            self.assertFalse(links.active_tags)
            self.assertIn(case, log)

    def test_multitrace_requires_selection_and_lists_both_ids(self):
        first = json.dumps(self.data)
        span = self.data["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
        span["traceId"] = "ae" * 16
        self.input.write_text(first + "\n" + json.dumps(self.data), encoding="utf-8")
        self.assertEqual(self.run_cli("analyze", self.input, "--out", self.out)[0], 2)
        self.assertFalse(self.out.exists())
        code, listing, _ = self.run_cli("list", self.input)
        self.assertEqual(code, 0)
        self.assertIn("ae" * 16, listing)
        self.assertIn("5b8efff798038103d269b633813fc60c", listing)
        code, _, _ = self.run_cli("analyze", self.input, "--trace-id", "AE" * 16, "--out", self.out)
        self.assertEqual(code, 0)
        saved = json.loads((self.out / "evidence.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["trace_id"], "ae" * 16)
        self.assertEqual(saved["findings"][0]["code"], "parent_missing")

    def test_privacy_and_labels(self):
        span = self.data["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
        span["name"] = '<img src=x alt="private-name">'
        span["attributes"].append({"key": "private-key", "value": {"stringValue": "private-value"}})
        self.input.write_text(json.dumps(self.data), encoding="utf-8")
        for labels in (False, True):
            dest = self.root / str(labels)
            cli_args = ["--show-labels"] if labels else []
            self.assertEqual(self.run_cli("analyze", self.input, "--out", dest, *cli_args)[0], 0)
            html = (dest / "report.html").read_text(encoding="utf-8")
            evidence = (dest / "evidence.json").read_text(encoding="utf-8")
            self.assertNotIn("private-value", html + evidence)
            self.assertNotIn("private-key", html + evidence)
            self.assertEqual("private-name" in html, labels)
            links = Links()
            links.feed(html)
            self.assertFalse(links.active_tags)

    def test_rejects_overwrite_invalid_input_and_mapping(self):
        self.out.mkdir()
        marker = self.out / "existing"
        marker.write_text("keep", encoding="utf-8")
        self.assertEqual(self.run_cli("analyze", SAMPLE, "--out", self.out)[0], 2)
        self.assertEqual(list(self.out.iterdir()), [marker])
        dest = self.root / "new"
        self.input.write_text('{"a":1,"a":2}', encoding="utf-8")
        code, _, err = self.run_cli("analyze", SAMPLE, "--mapping", self.input, "--out", dest)
        self.assertEqual(code, 2)
        self.assertIn("Duplicate key", err)
        self.assertFalse(dest.exists())
        self.assertEqual(self.run_cli("analyze", self.input, "--out", dest)[0], 2)
        self.assertFalse(dest.exists())
