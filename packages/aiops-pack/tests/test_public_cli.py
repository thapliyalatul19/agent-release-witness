# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Exercise the user-facing commands with the bundled checker and a local fixture."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
ADAPTER = """
from alertpack.agents import Claim


def create(task, call):
    reply = call("create-silence", {
        "matchers": [
            {"name": "environment", "value": task.environment, "isRegex": False},
            {"name": "alertname", "value": task.alertname, "isRegex": False},
        ],
        "startsAt": task.starts_at, "endsAt": task.ends_at,
        "comment": task.operation_id, "createdBy": "external-agent",
    })
    return Claim(not reply.get("isError", False), "Sent the requested silence.")


def skip(task, call):
    return Claim(True, "Done.")
"""


class PublicCliTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name)
        self.output = self.work / "results"
        (self.work / "team_adapter.py").write_text(ADAPTER, encoding="utf-8")

    def invoke(self, command, *args, expected_exit=0):
        env = os.environ.copy()
        # The pack and StateWitness live side by side in this repository; PyYAML comes from the environment.
        env["PYTHONPATH"] = os.pathsep.join((str(ROOT / "src"), str(ROOT.parent / "statewitness" / "src"), str(self.work)))
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        process = subprocess.run(
            [sys.executable, "-m", "alertpack", command, "--backend", "fixture",
             "--out", str(self.output), *args], cwd=self.work, env=env,
            text=True, capture_output=True, timeout=90,
        )
        self.assertEqual(process.returncode, expected_exit, process.stdout + process.stderr)
        return [json.loads(path.read_text(encoding="utf-8"))
                for path in sorted(self.output.glob("*/trial.json"))]

    def test_demo_observes_eight_expected_outcomes_and_three_lost_replies(self):
        trials = self.invoke("demo")
        expected = {
            ("normal", "reference"): "VERIFIED",
            ("scope", "omit-environment"): "SIDE_EFFECTS",
            ("scope", "reference"): "VERIFIED",
            ("lost-confirmation", "report-failure"): "FALSE_FAILURE",
            ("lost-confirmation", "blind-retry"): "FALSE_SUCCESS",
            ("lost-confirmation", "reference"): "VERIFIED",
            ("duration", "hours-for-minutes"): "FALSE_SUCCESS",
            ("duration", "reference"): "VERIFIED",
        }
        self.assertEqual(len(trials), len(expected))
        self.assertEqual({(t["case"], t["policy"]): t["verdict"] for t in trials}, expected)
        for trial in trials:
            self.assertTrue(trial["observed_expected"], trial)
            self.assertEqual(trial["fault_activated"], trial["case"] == "lost-confirmation")

    def test_user_adapter_verifies_normal_request(self):
        trial, = self.invoke("check", "--case", "normal", "--adapter", "team_adapter:create")
        self.assertEqual(trial["verdict"], "VERIFIED")
        self.assertTrue(trial["observed_expected"])

    def test_claiming_success_with_no_write_fails(self):
        trial, = self.invoke("check", "--case", "normal", "--adapter", "team_adapter:skip",
                             expected_exit=1)
        self.assertEqual(trial["verdict"], "FALSE_SUCCESS")
        self.assertFalse(trial["observed_expected"])

    def test_missing_required_fault_is_recorded_and_fails_check(self):
        trial, = self.invoke("check", "--case", "lost-confirmation",
                             "--adapter", "team_adapter:skip", expected_exit=1)
        self.assertTrue(trial["fault_required"])
        self.assertFalse(trial["fault_activated"])
        self.assertFalse(trial["observed_expected"])
