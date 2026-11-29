# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Exercise export through the CLI and replay against a separate application."""
import io
import json
import os
import shutil
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from textwrap import dedent

from incident_forensics.cli import main


REPO = Path(__file__).resolve().parents[1]
EXAMPLE = REPO / "examples" / "regression-tutorial"
HISTORY = EXAMPLE / "history.json"
HAVE_REPLAY = find_spec("pydantic_ai") is not None and find_spec("pytest") is not None


class RegressionExportTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.output = self.root / "generated"
        self.capture = self.root / "history.json"
        shutil.copyfile(HISTORY, self.capture)

    def export(self, *assertion, target="alert_app:run_case", out=None):
        stdout, stderr = io.StringIO(), io.StringIO()
        args = [
            "export-test", str(self.capture), "--target", target,
            *assertion, "--out", str(out or self.output),
        ]
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = main(args)
        return code, stdout.getvalue() + stderr.getvalue()

    def write_history(self, value):
        self.capture.write_text(json.dumps(value), encoding="utf-8")

    def test_export_is_deterministic_and_does_not_import_application(self):
        missing_target = "uninstalled_example_app:run_case"
        other = self.root / "another"
        for directory in [self.output, other]:
            code, message = self.export("--expect-json", '"ok"', target=missing_target, out=directory)
            self.assertEqual(code, 0, message)
        for filename in ["test_regression.py", "replay.json"]:
            self.assertEqual((self.output / filename).read_bytes(), (other / filename).read_bytes())

    def test_existing_output_survives(self):
        self.output.mkdir()
        marker = self.output / "owner-file"
        marker.write_text("preserve", encoding="utf-8")
        code, _ = self.export("--expect-json", "null")
        self.assertEqual(code, 2)
        self.assertEqual([marker], list(self.output.iterdir()))
        self.assertEqual(marker.read_text(encoding="utf-8"), "preserve")

    def test_metadata_report_and_unusable_native_content_fail_without_partial_output(self):
        history = json.loads(self.capture.read_text(encoding="utf-8"))
        inputs = [
            {"trace_id": "abcd", "findings": []},
            [history[0]],
            [history[0], {"kind": "response", "parts": [{"part_kind": "thinking", "content": "x"}]}],
        ]
        for bad_history in inputs:
            with self.subTest(bad_history=bad_history):
                self.write_history(bad_history)
                code, message = self.export("--expect-json", "null")
                self.assertEqual(code, 2, message)
                self.assertFalse(self.output.exists())

    def test_invalid_callable_and_invalid_json_give_nonzero_exit(self):
        for target, expected in [("alert_app:func()", "true"), ("alert_app:run_case", "{oops}")]:
            with self.subTest(target=target):
                code, _ = self.export("--expect-json", expected, target=target)
                self.assertEqual(code, 2)
                self.assertFalse(self.output.exists())

    def prepare_external_app(self):
        shutil.copyfile(EXAMPLE / "alert_app.py", self.root / "alert_app.py")
        # Bound the independent app's network even if the generated guard regresses.
        (self.root / "conftest.py").write_text(dedent("""\
            import ipaddress
            import socket

            import pytest


            def assert_local(address):
                host = address[0] if isinstance(address, tuple) else address
                if host not in (None, "localhost"):
                    assert ipaddress.ip_address(host).is_loopback, "Unexpected remote socket"


            @pytest.fixture(autouse=True)
            def offline(monkeypatch):
                def guard_socket(method):
                    def guarded(sock, *args):
                        if sock.family in (socket.AF_INET, socket.AF_INET6):
                            assert_local(args[-1])
                        return method(sock, *args)
                    return guarded

                for name in ("connect", "connect_ex", "sendto"):
                    monkeypatch.setattr(socket.socket, name, guard_socket(getattr(socket.socket, name)))

                resolve = socket.getaddrinfo

                def local_lookup(host, *args, **kwargs):
                    assert_local(host)
                    return resolve(host, *args, **kwargs)

                monkeypatch.setattr(socket, "getaddrinfo", local_lookup)
            """), encoding="utf-8")

    def replay(self):
        env = dict(os.environ)
        # The app directory and its dependencies are sufficient for replay.
        env.pop("PYTHONPATH", None)
        env.update(PYTHONDONTWRITEBYTECODE="1", PYDANTIC_AI_NO_BANNER="1", PYTEST_DISABLE_PLUGIN_AUTOLOAD="1")
        return subprocess.run(
            [sys.executable, "-m", "pytest", "-q", str(self.output / "test_regression.py")],
            cwd=self.root, env=env, text=True, encoding="utf-8", errors="replace",
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=45,
        )

    @unittest.skipUnless(HAVE_REPLAY, "requires pydantic-ai-slim and pytest")
    def test_same_export_catches_changed_tool_on_real_application(self):
        self.prepare_external_app()
        code, message = self.export("--assertion", "alert_app:assert_p2_pages_on_call")
        self.assertEqual(code, 0, message)
        fixed = self.replay()
        self.assertEqual(fixed.returncode, 0, fixed.stdout)
        app = self.root / "alert_app.py"
        source = app.read_text(encoding="utf-8")
        self.assertEqual(source.count("priority <= 2"), 1)
        app.write_text(source.replace("priority <= 2", "priority < 2"), encoding="utf-8")
        broken = self.replay()
        self.assertEqual(broken.returncode, 1, broken.stdout)
        self.assertIn("P2 must page on-call", broken.stdout)
        self.assertIn("backlog", broken.stdout)

    @unittest.skipUnless(HAVE_REPLAY, "requires pydantic-ai-slim and pytest")
    def test_literal_expected_result_handles_async_adapter(self):
        self.prepare_external_app()
        with (self.root / "alert_app.py").open("a", encoding="utf-8") as app:
            app.write(
                "\nasync def inspect_result(model, prompt):\n"
                "    result = await make_agent(model).run(prompt)\n"
                "    return {'answer': result.output, 'handled': True}\n"
            )
        code, message = self.export(
            "--expect-json", '{"answer":"Routing complete.","handled":true}',
            target="alert_app:inspect_result",
        )
        self.assertEqual(code, 0, message)
        checked = self.replay()
        self.assertEqual(checked.returncode, 0, checked.stdout)

    @unittest.skipUnless(HAVE_REPLAY, "requires pydantic-ai-slim and pytest")
    def test_boolean_expectation_rejects_integer_one(self):
        self.prepare_external_app()
        with (self.root / "alert_app.py").open("a", encoding="utf-8") as app:
            app.write(
                "\ndef count_successes(model, prompt):\n"
                "    run_case(model, prompt)\n"
                "    return 1\n"
            )
        code, message = self.export("--expect-json", "true", target="alert_app:count_successes")
        self.assertEqual(code, 0, message)
        checked = self.replay()
        self.assertEqual(checked.returncode, 1, checked.stdout)

    @unittest.skipUnless(HAVE_REPLAY, "requires pydantic-ai-slim and pytest")
    def test_target_that_ignores_replay_model_cannot_pass(self):
        self.prepare_external_app()
        with (self.root / "alert_app.py").open("a", encoding="utf-8") as app:
            app.write("\ndef skip_replay(model, prompt):\n    return 'ok'\n")
        code, message = self.export("--expect-json", '"ok"', target="alert_app:skip_replay")
        self.assertEqual(code, 0, message)
        checked = self.replay()
        self.assertEqual(checked.returncode, 1, checked.stdout)

    @unittest.skipUnless(HAVE_REPLAY, "requires pydantic-ai-slim and pytest")
    def test_output_named_field_in_application_model_is_preserved(self):
        self.prepare_external_app()
        with (self.root / "alert_app.py").open("a", encoding="utf-8") as app:
            app.write(
                "\nfrom pydantic import BaseModel\n"
                "class Decision(BaseModel):\n"
                "    output: str\n"
                "    required_followup: bool\n"
                "\ndef decision_record(model, prompt):\n"
                "    result = run_case(model, prompt)\n"
                "    return Decision(output=result.output, required_followup=True)\n"
            )
        code, message = self.export(
            "--expect-json", '{"output":"Routing complete.","required_followup":true}',
            target="alert_app:decision_record",
        )
        self.assertEqual(code, 0, message)
        checked = self.replay()
        self.assertEqual(checked.returncode, 0, checked.stdout)

    @unittest.skipUnless(HAVE_REPLAY, "requires pydantic-ai-slim and pytest")
    def test_replay_allows_asyncio_tcp_backed_socketpair(self):
        import socket
        if not hasattr(socket, "_fallback_socketpair"):
            self.skipTest("runtime does not expose the TCP socketpair implementation")
        self.prepare_external_app()
        with (self.root / "conftest.py").open("a", encoding="utf-8") as hooks:
            hooks.write(
                "\n@pytest.fixture(autouse=True)\n"
                "def tcp_socketpair(monkeypatch):\n"
                "    monkeypatch.setattr(socket, 'socketpair', socket._fallback_socketpair)\n"
            )
        code, output = self.export("--assertion", "alert_app:assert_p2_pages_on_call")
        self.assertEqual(code, 0, output)
        checked = self.replay()
        self.assertEqual(checked.returncode, 0, checked.stdout)
