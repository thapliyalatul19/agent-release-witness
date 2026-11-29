# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Disposable real Alertmanager and MCP server, started through a local Docker engine."""
from __future__ import annotations

import json
import queue
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from contextlib import ExitStack
from functools import lru_cache
from pathlib import Path
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener


ALERTMANAGER_VERSION = "0.35.0"
MCP_PACKAGE_VERSION = "1.0.1"
_MAX_LINE = 1024 * 1024


def _docker(*args: str, timeout: int = 30) -> str:
    result = subprocess.run(
        ["docker", *args], capture_output=True, text=True, timeout=timeout, check=False
    )
    if result.returncode:
        detail = result.stderr.strip() or result.stdout.strip()
        raise RuntimeError(f"Docker {args[0]} failed: {detail[-2000:]}")
    return result.stdout.strip()


@lru_cache(maxsize=1)
def _build_image() -> tuple[str, str]:
    # Every case in a run uses the same build, including a failed preflight.
    if shutil.which("docker") is None:
        return "", "Live mode requires Docker with a local Linux containers engine."
    context = str(Path(__file__).with_name("docker"))
    try:
        return _docker("build", "--quiet", context, timeout=600), ""
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        return "", str(error)


def _remove(kind: str, name: str) -> None:
    args = ["container", "rm", "--force", "--volumes"] if kind == "container" else ["network", "rm"]
    result = subprocess.run(["docker", *args, name], capture_output=True, timeout=30)
    if result.returncode and b"not found" not in result.stderr and b"No such" not in result.stderr:
        raise RuntimeError(f"Could not remove test {kind} {name}: {result.stderr.decode(errors='replace')}")


class _McpSession:
    """Single sequential stdio session to the actual server inside the case container."""

    def __init__(self, container: str, stack: ExitStack):
        self.counter = 0
        self.pending: queue.Queue = queue.Queue()
        self.stderr = stack.enter_context(tempfile.TemporaryFile())
        self.process = subprocess.Popen(
            ["docker", "exec", "-i", container, "node", "/opt/mcp/build/index.js"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.stderr,
        )
        stack.callback(self.close)
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        info = self.request("initialize", {
            "protocolVersion": "2024-11-05", "capabilities": {},
            "clientInfo": {"name": "alertmanager-reliability-pack", "version": "0.1.0"},
        })
        if info.get("protocolVersion") != "2024-11-05":
            raise RuntimeError(f"Unsupported MCP protocol version: {info.get('protocolVersion')!r}")
        self.server_info = info.get("serverInfo", {})
        if "tools" not in info.get("capabilities", {}):
            raise RuntimeError("MCP server did not negotiate the tools capability")
        self._send({"method": "notifications/initialized"})
        listing = self.request("tools/list", {})
        self.tools = {entry["name"] for entry in listing.get("tools", [])}
        if not {"create-silence", "get-silences"}.issubset(self.tools):
            raise RuntimeError(f"MCP server did not advertise the expected tools: {sorted(self.tools)}")

    def _read(self):
        try:
            while True:
                line = self.process.stdout.readline(_MAX_LINE + 1)
                if not line:
                    raise EOFError("MCP server closed stdout")
                if len(line) > _MAX_LINE:
                    raise ValueError("MCP response exceeded 1 MiB")
                self.pending.put(json.loads(line))
        except (EOFError, ValueError, OSError) as exc:
            self.pending.put(exc)

    def _send(self, message: dict):
        line = json.dumps({"jsonrpc": "2.0", **message}, separators=(",", ":")).encode()
        self.process.stdin.write(line + b"\n")
        self.process.stdin.flush()

    def request(self, method: str, params: dict) -> dict:
        self.counter += 1
        self._send({"id": self.counter, "method": method, "params": params})
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            try:
                item = self.pending.get(timeout=max(0, deadline - time.monotonic()))
            except queue.Empty:
                break
            if isinstance(item, BaseException):
                raise RuntimeError(f"MCP stdio failed during {method}: {item}") from item
            if not isinstance(item, dict) or item.get("jsonrpc") != "2.0":
                raise RuntimeError("Malformed MCP message")
            if "id" not in item:  # server notification
                continue
            if item.get("id") != self.counter or "error" in item:
                raise RuntimeError(f"MCP error during {method}: {item.get('error', 'unexpected response ID')}")
            if not isinstance(item.get("result"), dict):
                raise RuntimeError(f"MCP {method} did not return a result object")
            return item["result"]
        raise TimeoutError(f"MCP {method} timed out")

    def close(self):
        if self.process.stdin:
            try:
                self.process.stdin.close()
            except BrokenPipeError:
                pass
        try:
            self.process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(timeout=5)
        self.reader.join(timeout=1)
        self.process.stdout.close()


class LiveCase:
    """Each context owns one fresh Alertmanager, MCP session, and dedicated Docker network."""

    def __init__(self):
        self.name = f"alertpack-{uuid.uuid4().hex}"
        self.network = self.name + "-net"
        self.url = ""
        self.stack = ExitStack()

    def __enter__(self):
        image, build_error = _build_image()
        if build_error:
            raise RuntimeError(build_error)
        try:
            self.stack.callback(_remove, "network", self.network)
            _docker("network", "create", self.network)
            self.stack.callback(_remove, "container", self.name)
            _docker("run", "-d", "--name", self.name, "--network", self.network,
                    "--publish", "127.0.0.1::9093", "--memory", "384m", "--cpus", "1",
                    "--pids-limit", "96", "--read-only", "--tmpfs", "/tmp:rw,size=32m,mode=1777",
                    "--cap-drop", "ALL", "--security-opt", "no-new-privileges", image)
            published = _docker("port", self.name, "9093/tcp")
            host, port = published.rsplit(":", 1)
            if host != "127.0.0.1" or not port.isdecimal():
                raise RuntimeError(f"Expected one loopback port mapping, got {published!r}")
            self.url = f"http://127.0.0.1:{port}"
            self._check_version()
            self.session = _McpSession(self.name, self.stack)
            self.versions = {
                "alertmanager": ALERTMANAGER_VERSION, "alertmanager-mcp-package": MCP_PACKAGE_VERSION,
                "mcp_server_info": self.session.server_info, "docker_image_id": image,
            }
            return self
        except BaseException:
            self.stack.close()
            raise

    def _check_version(self):
        opener = build_opener(ProxyHandler({}))
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            try:
                with opener.open(self.url + "/api/v2/status", timeout=1) as response:
                    observed = json.load(response)["versionInfo"]["version"]
                if observed != ALERTMANAGER_VERSION:
                    raise RuntimeError(f"Expected Alertmanager {ALERTMANAGER_VERSION}, got {observed}")
                return
            except URLError:
                time.sleep(0.2)
        raise RuntimeError("Disposable Alertmanager did not become ready: " + _docker("logs", self.name)[-1000:])

    def call(self, tool: str, args: dict) -> dict:
        return self.session.request("tools/call", {"name": tool, "arguments": args})

    def __exit__(self, *exc):
        return self.stack.__exit__(*exc)
