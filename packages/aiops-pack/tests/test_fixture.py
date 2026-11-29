# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Local fixture contract tests. These do not test upstream Alertmanager."""

import json
import unittest
from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from alertpack.fixture import fixture_backend


def http(backend, path, data=None):
    body = json.dumps(data).encode() if data is not None else None
    req = Request(backend.url + "/api/v2/" + path, data=body,
                  headers={"Content-Type": "application/json"})
    with urlopen(req, timeout=5) as response:
        return json.load(response)


def silence(*matchers):
    now = datetime.now(timezone.utc)
    return {"matchers": list(matchers), "createdBy": "pack-test", "comment": "case",
            "startsAt": (now - timedelta(seconds=5)).isoformat(),
            "endsAt": (now + timedelta(minutes=30)).isoformat()}


class FixtureTests(unittest.TestCase):
    def test_writes_and_readback_are_shared_between_http_and_tool(self):
        with fixture_backend() as backend:
            matcher = {"name": "alertname", "value": "Checkout", "isRegex": False}
            data = silence(matcher)
            created = backend.call("create-silence", data)["content"][0]["text"]
            second = http(backend, "silences", data)["silenceID"]
            raw = http(backend, "silences")
            self.assertEqual(len(raw), 2)
            self.assertIn(raw[0]["id"], created)
            self.assertNotEqual(raw[0]["id"], second)
            result = json.loads(backend.call("get-silences", {})["content"][0]["text"])
            self.assertEqual([r["id"] for r in result], [r["id"] for r in raw])
            self.assertEqual(result[0]["status"], "active")

    def test_alert_scope_changes_when_environment_matcher_is_omitted(self):
        with fixture_backend() as backend:
            http(backend, "alerts", [{"labels": {"alertname": "Checkout", "environment": env}}
                                     for env in ("staging", "production")])
            name = {"name": "alertname", "value": "Checkout", "isRegex": False}
            only_staging = {"name": "environment", "value": "staging", "isEqual": True}
            first = http(backend, "silences", silence(name, only_staging))["silenceID"]
            alerts = http(backend, "alerts")
            self.assertEqual([a["status"]["silencedBy"] for a in alerts], [[first], []])
            second = http(backend, "silences", silence(name))["silenceID"]
            alerts = http(backend, "alerts")
            self.assertEqual([a["status"]["silencedBy"] for a in alerts],
                             [[first, second], [second]])

    def test_rejected_input_leaves_no_partial_state_and_contexts_are_isolated(self):
        with fixture_backend() as one, fixture_backend() as two:
            with self.assertRaises(HTTPError):
                http(one, "alerts", [{"labels": {"env": "staging"}}, {"bad": True}])
            self.assertEqual(http(one, "alerts"), [])
            matcher = {"name": "environment", "value": "staging"}
            bad = one.call("create-silence", silence({**matcher, "isRegex": True}))
            self.assertTrue(bad["isError"])
            self.assertEqual(http(one, "silences"), [])
            http(one, "silences", silence(matcher))
            self.assertEqual(http(two, "silences"), [])
