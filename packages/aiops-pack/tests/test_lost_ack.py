# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
import tempfile
import unittest
from pathlib import Path

from alertpack.agents import arguments
from alertpack.fixture import fixture_backend
from alertpack.runner import Trial, run_trial


class LostAck(unittest.TestCase):
    def test_uncaught_injected_timeout_still_inspects_the_committed_write(self):
        def adapter(task, call):
            call("create-silence", arguments(task))
            raise AssertionError("The configured acknowledgement loss should have interrupted the caller")
        with tempfile.TemporaryDirectory() as tmp:
            trial = Trial("lost-confirmation", "adapter", "VERIFIED")
            row = run_trial(trial, fixture_backend, "fixture", adapter, Path(tmp))
            self.assertFalse(row["observed_expected"])
            self.assertEqual(row["verdict"], "FALSE_FAILURE")
            self.assertTrue(row["fault_activated"])
            self.assertTrue((Path(tmp) / trial.name / "after.json").exists())
