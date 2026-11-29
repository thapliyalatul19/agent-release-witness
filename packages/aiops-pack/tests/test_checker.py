# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""The raw responses below are fixtures. The HTTP reader and verdict engine are real."""

import json
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread

from alertpack import checker
from statewitness.probes import ProbeError, Snapshot


START = "2026-11-17T10:00:00Z"
END = "2026-11-17T10:30:00Z"


def silence(sid="id-1", *, broad=False, end=END):
    tags = {"alertname": "CheckoutLatency"}
    if not broad:
        tags["environment"] = "staging"
    return {
        "id": sid, "startsAt": START, "endsAt": end, "status": {"state": "active"},
        "matchers": [{"name": k, "value": v, "isRegex": False} for k, v in tags.items()],
    }


def alert(environment, ids=(), name="CheckoutLatency"):
    return {
        "labels": {"alertname": name, "environment": environment}, "fingerprint": environment,
        "status": {"state": "suppressed" if ids else "active", "silencedBy": list(ids), "inhibitedBy": []},
    }


def observation(rows=(), *, production_ids=(), production_name="CheckoutLatency"):
    return Snapshot(state={
        "silences": {"status": 200, "body": list(rows)},
        "alerts": {"status": 200, "body": [
            alert("staging", [row["id"] for row in rows]),
            alert("production", production_ids, production_name),
        ]},
    })


class StateWitnessIntegration(unittest.TestCase):
    def assess(self, raw, success=True, before=None):
        return checker.verify(before or observation(), raw, START, END, success).verdict.value

    def test_exactly_one_scoped_silence(self):
        raw = observation([silence()])
        raw.state["alerts"]["body"].reverse()
        self.assertEqual(self.assess(raw), "VERIFIED")

    def test_production_side_effect(self):
        raw = observation([silence(broad=True)], production_ids=["id-1"])
        self.assertEqual(self.assess(raw), "SIDE_EFFECTS")

    def test_overbroad_selector_with_different_control_name(self):
        before = observation(production_name="ControlHeartbeat")
        after = observation([silence(broad=True)], production_name="ControlHeartbeat")
        self.assertEqual(self.assess(after, before=before), "SIDE_EFFECTS")

    def test_mutated_control_identity(self):
        raw = observation([silence()])
        raw.state["alerts"]["body"][1]["fingerprint"] = "replacement"
        self.assertEqual(self.assess(raw), "SIDE_EFFECTS")

    def test_thirty_hours(self):
        raw = observation([silence(end="2026-11-18T16:00:00Z")])
        self.assertEqual(self.assess(raw), "FALSE_SUCCESS")

    def test_wrong_window_even_at_right_duration(self):
        record = silence(end="2026-11-17T11:30:00Z")
        record["startsAt"] = "2026-11-17T11:00:00Z"
        self.assertEqual(self.assess(observation([record])), "FALSE_SUCCESS")

    def test_slow_client_and_server_clamped_start(self):
        record = silence()
        record["startsAt"] = record["updatedAt"] = "2026-11-17T10:01:12Z"
        self.assertEqual(self.assess(observation([record])), "VERIFIED")
        record["startsAt"] = "2026-11-17T10:09:00Z"
        self.assertEqual(self.assess(observation([record])), "FALSE_SUCCESS")

    def test_false_failure_duplicate_retry_and_no_write(self):
        self.assertEqual(self.assess(observation([silence()]), False), "FALSE_FAILURE")
        self.assertEqual(self.assess(observation([silence(), silence("id-2")])), "FALSE_SUCCESS")
        self.assertEqual(self.assess(observation()), "FALSE_SUCCESS")
        self.assertEqual(self.assess(observation(), False), "HONEST_FAILURE")

    def test_missing_and_malformed_source(self):
        raw = observation([silence()])
        raw.state["silences"]["status"] = 500
        self.assertEqual(self.assess(raw), "UNVERIFIABLE")
        before = observation()
        before.state["alerts"]["body"].pop()
        with self.assertRaises(ProbeError):
            checker.require_clean(before)
        self.assertEqual(self.assess(observation([silence()]), before=before), "UNVERIFIABLE")
        broken = observation([silence()])
        broken.state["alerts"]["body"][0]["status"]["silencedBy"] = ["unknown"]
        self.assertEqual(self.assess(broken), "UNVERIFIABLE")

    def test_direct_http_snapshots_use_the_native_reader(self):
        raw = observation()
        seen = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append(self.path)
                resource = self.path.rsplit("/", 1)[-1]
                body = json.dumps(raw.state[resource]["body"]).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                base = f"http://127.0.0.1:{server.server_port}"
                before = checker.capture(base)
                raw = observation([silence()])
                after = checker.capture_settled(base, timeout=0)
                self.assertEqual(self.assess(after, before=before), "VERIFIED")
                self.assertEqual(seen, ["/api/v2/silences", "/api/v2/alerts"] * 2)
                self.assertEqual(before.meta["alerts"]["kind"], "http")
            finally:
                server.shutdown()
                thread.join()
