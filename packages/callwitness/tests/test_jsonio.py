# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
import tempfile
import unittest
from pathlib import Path

from callwitness.acquire import AcquisitionError, import_calls
from callwitness.cli import read_json
from callwitness.engine import InputError, analyze
from callwitness.jsonio import loads


def trace(token):
    return ('{"jsonrpc":"2.0","id":9,"method":"tools/call","params":{"name":"cost",'
            '"arguments":{"value":' + token + ',"note":"PRIVATE_MARKER"}}}')


class JSONNumberTests(unittest.TestCase):
    def test_raw_trace_rejects_lossy_and_nonfinite_numbers_without_echo(self):
        for token in ("NaN", "-Infinity", "1e400", "1e-9999", "9007199254740992.1",
                      "0.12345678901234567890123456", "9" * 4301):
            with self.subTest(size=len(token)), self.assertRaises(AcquisitionError) as raised:
                import_calls([trace(token)], "cost-run")
            self.assertEqual(str(raised.exception), "Invalid MCP JSON-RPC message at line 1.")

    def test_catalog_rejects_lossy_bound_and_overlong_integer(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "catalog.json")
            for token in ("9007199254740992.1", "1e-9999", "7" * 4301):
                with self.subTest(size=len(token)):
                    path.write_text('{"tools":[{"name":"PRIVATE_MARKER","inputSchema":{"type":"object",'
                                    '"properties":{"v":{"minimum":' + token + '}}}}]}', encoding="utf-8")
                    with self.assertRaises(InputError) as raised:
                        read_json(path)
                    self.assertNotIn("PRIVATE_MARKER", str(raised.exception))
                    self.assertNotIn(token, str(raised.exception))

    def test_common_fractions_survive_roundtrip_and_validate(self):
        cat = loads('{"tools":[{"name":"cost","inputSchema":{"type":"object",'
                    '"properties":{"value":{"multipleOf":0.1}}}}]}')
        calls = import_calls([trace("0.3000")], "cost-run")
        self.assertEqual(calls["calls"][0]["arguments"]["value"], 0.3)
        self.assertEqual(analyze(cat, cat, calls)["summary"]["retained"], 1)

    def test_duplicate_object_keys_rejected(self):
        with self.assertRaisesRegex(ValueError, "Duplicate JSON keys"):
            loads('{"a":1,"a":2}')
