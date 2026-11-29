# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
import base64
import hashlib
import re
import unittest
from html.parser import HTMLParser

from callwitness.report import render_html


def _report():
    issue = {"path": "/region", "keyword": "required", "message": "Required property is absent."}
    statuses = [
        ("triage:1", "triage", "regression", [], [issue]),
        ("next:2", "overnight", "regression", [], [issue]),
        ("check:3", "audit", "retained", [], []),
        ("past:4", "audit", "baseline_invalid", [issue], [issue]),
        ("retry:5", "audit", "recovered", [issue], []),
    ]
    return {
        "version": 1,
        "summary": {"total": 5, "retained": 1, "regression": 2, "baseline_invalid": 1, "recovered": 1},
        "calls": [
            {"id": case, "tool": "lookup", "workflow": workflow, "status": status, "before": old, "after": new}
            for case, workflow, status, old, new in statuses
        ],
        "coverage": {
            "baseline_tools": ["lookup", "legacy"], "candidate_tools": ["lookup", "help"],
            "observed_tools": ["lookup"], "unobserved_candidate_tools": ["help"],
        },
        "catalog": {"added": ["help"], "removed": ["legacy"], "changed_input": ["lookup"]},
    }


class _Parser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows = []
        self.tags = []
        self.refs = []
        self.text = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.tags.append(tag)
        self.refs.extend(attrs[name] for name in ("href", "src") if name in attrs)
        if tag == "tr" and "data-status" in attrs:
            self.rows.append(attrs)

    def handle_data(self, data):
        self.text.append(data)


class ReportTests(unittest.TestCase):
    def test_all_impacts_and_catalog_are_visible_without_script(self):
        doc = render_html(_report())
        parser = _Parser()
        parser.feed(doc)
        self.assertEqual(
            [row["data-status"] for row in parser.rows],
            ["regression", "regression", "baseline_invalid", "recovered", "retained"],
        )
        self.assertTrue(all("hidden" not in row for row in parser.rows))
        self.assertIn("2 recorded calls regress", parser.text)
        self.assertIn("The candidate rejects previously accepted inputs from 2 workflows.", parser.text)
        for item in ("1 / 2", "help", "legacy", "/region", "required"):
            self.assertIn(item, parser.text)
        self.assertTrue(all(ref.startswith("#") for ref in parser.refs))

    def test_raw_inputs_never_enter_report_and_untrusted_labels_are_text(self):
        report = _report()
        hostile = '</script><img src=x onerror="alert(1)">'
        report["calls"][0].update(id=hostile, arguments={"token": "argument-secret"})
        report["calls"][0]["after"][0]["message"] = hostile
        report["catalog"]["added"] = [hostile]
        doc = render_html(report)
        parser = _Parser()
        parser.feed(doc)
        self.assertNotIn("img", parser.tags)
        self.assertEqual(parser.tags.count("script"), 1)
        self.assertIn(hostile, parser.text)
        self.assertNotIn("argument-secret", doc)
        self.assertNotIn(hostile, doc)

    def test_offline_filter_script_matches_content_policy(self):
        doc = render_html(_report())
        contents = re.search(r"<script>(.*?)</script>", doc, flags=re.S).group(1)
        digest = base64.b64encode(hashlib.sha256(contents.encode()).digest()).decode()
        self.assertIn(f"script-src 'sha256-{digest}'", doc)
        self.assertIn("default-src 'none'", doc)

    def test_distinguishes_clean_inputs_from_unusable_baseline(self):
        for status, expected in [("retained", "No recorded calls regress"), ("recovered", "No baseline-valid calls")]:
            report = _report()
            report["calls"] = [call for call in report["calls"] if call["status"] == status]
            report["summary"].update(retained=0, regression=0, baseline_invalid=0, recovered=0, total=1)
            report["summary"][status] = 1
            self.assertIn(f'<h1 id="headline">{expected}</h1>', render_html(report))


if __name__ == "__main__":
    unittest.main()
