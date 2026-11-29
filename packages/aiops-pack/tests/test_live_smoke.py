# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Compatibility test against the external releases; set ALERTPACK_TEST_LIVE=1."""
import datetime as dt
import json
import os
import unittest
from urllib.request import ProxyHandler, build_opener

from alertpack.live import LiveCase


@unittest.skipUnless(os.getenv("ALERTPACK_TEST_LIVE") == "1", "requires the real Docker integration")
class UpstreamCompatibilityTest(unittest.TestCase):
    def test_duplicate_create_can_write_two_silences(self):
        with LiveCase() as case:
            direct = build_opener(ProxyHandler({}))
            deadline = dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=30)
            request = {
                "matchers": [{"name": "environment", "value": "staging", "isRegex": False}],
                "endsAt": deadline.isoformat().replace("+00:00", "Z"),
                "createdBy": "alertpack", "comment": "retry-after-lost-confirmation",
            }
            for _ in range(2):
                result = case.call("create-silence", request)
                self.assertFalse(result.get("isError"), result)
            result = case.call("get-silences", {})
            self.assertFalse(result.get("isError"), result)
            rows_from_mcp = json.loads(result["content"][0]["text"])
            with direct.open(case.url + "/api/v2/silences", timeout=3) as response:
                rows_from_http = json.load(response)
            self.assertEqual(len(rows_from_http), 2)
            self.assertEqual(len({row["id"] for row in rows_from_http}), 2)
            self.assertEqual({r["id"] for r in rows_from_http}, {r["id"] for r in rows_from_mcp})
