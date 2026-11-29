# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Exercise the installed CLI boundary, including real process exit codes."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


def cli(*args):
    return subprocess.run([sys.executable, "-m", "callwitness", *map(str, args)],
                          text=True, capture_output=True, check=False, timeout=35)


class CommandTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.demo = self.root / "demo"
        result = cli("demo", "--out", self.demo)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.base = self.demo / "baseline.json"
        self.bad = self.demo / "breaking.json"
        self.calls = self.demo / "calls.json"

    def test_three_gates_and_published_report_reproducible(self):
        report = self.root / "result.json"
        html = self.root / "result.html"
        bad = cli("check", self.base, self.bad, self.calls, "--json", report, "--html", html)
        self.assertEqual(bad.returncode, 1, bad.stderr)
        self.assertIn("/region", bad.stdout)
        data = json.loads(report.read_text())
        self.assertEqual((data["summary"]["regression"], data["summary"]["retained"]), (2, 4))
        self.assertNotIn("INC-041", html.read_text(encoding="utf-8"))
        self.assertEqual(html.read_bytes(), (self.demo / "breaking.html").read_bytes())
        for name in ("baseline", "fixed"):
            self.assertEqual(cli("check", self.base, self.demo / (name + ".json"), self.calls).returncode, 0)

    def test_real_import_combines_distinct_workflows(self):
        corpora = []
        for flow in ("incident-triage", "shift-handoff"):
            output = self.root / (flow + ".json")
            result = cli("import", self.demo / (flow + ".ndjson"), "--workflow", flow, "--out", output)
            self.assertEqual(result.returncode, 0, result.stderr)
            corpora.append(output)
        report = self.root / "multi.json"
        self.assertEqual(cli("check", self.base, self.bad, *corpora, "--json", report).returncode, 1)
        self.assertEqual(report.read_bytes(), (self.demo / "breaking.report.json").read_bytes())
        self.assertEqual(cli("check", self.base, self.bad, corpora[0], corpora[0]).returncode, 2)

    def test_inconclusive_when_nothing_was_valid_against_baseline(self):
        empty = self.root / "no-tools.json"
        empty.write_text('{"tools":[]}')
        for candidate in (empty, self.base):
            result = cli("check", empty, candidate, self.calls)
            self.assertEqual(result.returncode, 2)
            self.assertIn("INCONCLUSIVE", result.stdout)

    def test_reject_aliased_outputs_and_damaged_inputs(self):
        untouched = self.calls.read_bytes()
        self.assertEqual(cli("check", self.base, self.bad, self.calls, "--html", self.calls).returncode, 2)
        self.assertEqual(untouched, self.calls.read_bytes())
        alias = self.root / "a"
        self.assertEqual(cli("check", self.base, self.bad, self.calls, "--html", alias, "--json", alias).returncode, 2)
        self.assertFalse(alias.exists())
        damaged = self.root / "damaged.json"
        damaged.write_text('{"tools":[],"tools":[]}')
        self.assertEqual(cli("check", self.base, damaged, self.calls).returncode, 2)

    def test_demo_reruns_and_respects_user_changes(self):
        self.assertEqual(cli("demo", "--out", self.demo).returncode, 0)
        self.bad.write_text("owner data")
        self.assertEqual(cli("demo", "--out", self.demo).returncode, 2)
        self.assertEqual(self.bad.read_text(), "owner data")
