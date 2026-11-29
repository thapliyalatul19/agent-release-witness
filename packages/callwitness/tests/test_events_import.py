# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""CallWitness reads the shared recorder's events.ndjson: calls for the corpus, full schemas for the catalog."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from agent_release_witness.recorder import Recorder
from callwitness.acquire import AcquisitionError, catalog_from_events, import_calls
from callwitness.engine import analyze

SCHEMA = {"type": "object", "properties": {"order_id": {"type": "integer"}}, "required": ["order_id"], "additionalProperties": False}
TOOLS = [{"name": "get_order", "inputSchema": SCHEMA}, {"name": "list_orders", "inputSchema": {"type": "object"}}]


def line(**msg) -> bytes:
    return json.dumps({"jsonrpc": "2.0", **msg}).encode()


def cli(*args):
    return subprocess.run([sys.executable, "-m", "callwitness", *map(str, args)], text=True, capture_output=True, check=False, timeout=35)


class EventsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.log = self.root / "events.ndjson"
        self.record(self.log)

    @staticmethod
    def record(path, end=True, keep_arguments=True):
        rec = Recorder(path, keep_arguments, run_id="r1")
        rec.client_line(line(id=1, method="tools/list"))
        rec.server_line(line(id=1, result={"tools": TOOLS}))
        rec.client_line(line(id=2, method="tools/call", params={"name": "get_order", "arguments": {"order_id": 1001}}))
        rec.server_line(line(id=2, result={"content": []}))
        if end:
            rec.close(0)

    def lines(self, path=None):
        return (path or self.log).read_text(encoding="utf-8").splitlines()

    def test_calls_become_a_corpus_that_says_the_recording_is_whole(self):
        corpus = import_calls(self.lines(), "refund")
        self.assertEqual(corpus["version"], 1)
        (call,) = corpus["calls"]
        self.assertEqual((call["workflow"], call["tool"], call["arguments"]), ("refund", "get_order", {"order_id": 1001}))
        self.assertEqual(corpus["capture"], {"status": "complete", "reasons": []})
        # a corpus with the extra key still checks as before
        self.assertEqual(analyze({"tools": TOOLS}, {"tools": TOOLS}, corpus)["summary"]["retained"], 1)

    def test_a_cut_recording_is_marked_in_the_corpus(self):
        cut = self.root / "cut.ndjson"
        self.record(cut, end=False)
        self.assertEqual(import_calls(self.lines(cut), "refund")["capture"]["status"], "incomplete")

    def test_a_recording_without_argument_values_is_refused(self):
        redacted = self.root / "redacted.ndjson"
        self.record(redacted, keep_arguments=False)
        with self.assertRaisesRegex(AcquisitionError, "without argument values"):
            import_calls(self.lines(redacted), "refund")

    def test_the_catalog_keeps_every_input_schema(self):
        catalog = catalog_from_events(self.lines())
        self.assertEqual(catalog, {"tools": [{"name": "get_order", "inputSchema": SCHEMA}, {"name": "list_orders", "inputSchema": {"type": "object"}}]})

    def test_a_log_with_no_tool_list_has_no_catalog(self):
        rec = Recorder(self.root / "nolist.ndjson", run_id="r2")
        rec.close(0)
        with self.assertRaisesRegex(AcquisitionError, "no tool catalog"):
            catalog_from_events(self.lines(self.root / "nolist.ndjson"))

    def test_raw_json_rpc_import_is_unchanged(self):
        raw = [json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "t", "arguments": {"a": 1}}})]
        self.assertEqual(import_calls(raw, "w"), {"version": 1, "calls": [{"id": "w:1", "workflow": "w", "tool": "t", "arguments": {"a": 1}}]})
        with self.assertRaises(AcquisitionError):
            import_calls(['{"tool": "t"}'], "w")

    def test_command_line_import_and_snapshot_from_events(self):
        corpus, catalog = self.root / "calls.json", self.root / "catalog.json"
        done = cli("import", self.log, "--workflow", "refund", "--out", corpus)
        self.assertEqual(done.returncode, 0, done.stderr)
        done = cli("snapshot", "--from-events", self.log, "--out", catalog)
        self.assertEqual(done.returncode, 0, done.stderr)
        checked = cli("check", catalog, catalog, corpus)
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        both = cli("snapshot", "--from-events", self.log, "--out", self.root / "x.json", "--", "server")
        self.assertNotEqual(both.returncode, 0)

    def test_command_line_import_warns_about_a_cut_recording(self):
        cut = self.root / "cut.ndjson"
        self.record(cut, end=False)
        done = cli("import", cut, "--workflow", "refund", "--out", self.root / "c.json")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("incomplete", done.stderr)


if __name__ == "__main__":
    unittest.main()
