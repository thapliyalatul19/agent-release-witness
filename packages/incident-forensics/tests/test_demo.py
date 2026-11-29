# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from incident_forensics.demo import _open_ticket, _Trace, create_demo


def spans_for(doc, service):
    for batch in doc["resourceSpans"]:
        if batch["resource"]["attributes"][0]["value"]["stringValue"] == service:
            return batch["scopeSpans"][0]["spans"]
    return []


class TicketDemoTests(unittest.TestCase):
    def test_real_rows_produce_the_recorded_receipts(self):
        for constrained, expected in ((False, [1, 2]), (True, [1, 1])):
            with self.subTest(constrained=constrained), closing(sqlite3.connect(":memory:")) as db:
                db.execute("CREATE TABLE tickets(id INTEGER PRIMARY KEY, operation TEXT NOT NULL)")
                if constrained:
                    db.execute("CREATE UNIQUE INDEX by_operation ON tickets(operation)")
                trace = _Trace()
                for _ in range(2):
                    client = trace.start("triage-agent", "open ticket", 3)
                    _open_ticket(db, trace, client, "request-under-test")
                    self.assertFalse(db.in_transaction)
                row_ids = [row[0] for row in db.execute("SELECT id FROM tickets ORDER BY id")]
                self.assertEqual(row_ids, sorted(set(expected)))
                receipts = [span["events"][0]["attributes"][0]["value"]["stringValue"]
                            for span in trace.spans["ticket-store"]]
                self.assertEqual(receipts, [f"TKT-{row_id:04d}" for row_id in expected])

    def test_client_only_is_the_same_observation_with_server_removed(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = create_demo(Path(tmp))
            exports = {k: json.loads(path.read_text(encoding="utf-8")) for k, path in paths.items()}
            duplicate = exports["duplicate"]
            client_side = exports["client-only"]
            self.assertEqual(spans_for(duplicate, "triage-agent"), spans_for(client_side, "triage-agent"))
            self.assertFalse(spans_for(client_side, "ticket-store"))
            root, first, second = spans_for(duplicate, "triage-agent")
            self.assertEqual(first["status"]["code"], 2)
            self.assertEqual(first["events"][0]["name"], "exception")
            self.assertEqual(second["status"]["code"], 1)
            for client, server in zip((first, second), spans_for(duplicate, "ticket-store")):
                self.assertEqual(client["parentSpanId"], root["spanId"])
                self.assertEqual(server["parentSpanId"], client["spanId"])
                self.assertLessEqual(int(client["startTimeUnixNano"]), int(server["startTimeUnixNano"]))
                self.assertLessEqual(int(server["endTimeUnixNano"]), int(client["endTimeUnixNano"]))

    def test_preexisting_file_is_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            existing = directory / "fixed.otlp.json"
            existing.write_text("prior data", encoding="utf-8")
            with self.assertRaises(FileExistsError):
                create_demo(directory)
            self.assertEqual(existing.read_text(encoding="utf-8"), "prior data")
            self.assertEqual(set(directory.iterdir()), {existing})
