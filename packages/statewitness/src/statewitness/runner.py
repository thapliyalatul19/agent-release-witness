# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Run an agent command between two snapshots and judge the result."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path as FsPath
from typing import Any, Optional

from .evidence import load_calls
from .paths import MISSING, fmt, lookup, value_matches
from .probes import ProbeError, Snapshot, take_snapshot
from .tap import ENV_LOG
from .verdict import Result, Verdict, evaluate, unverifiable

MAX_CAPTURE = 1_000_000


def call_log_path(spec: Any, override: Optional[str] = None) -> Optional[FsPath]:
    raw = override or spec.call_log
    if not raw:
        return None
    p = FsPath(os.path.expandvars(str(raw))).expanduser()
    return p if p.is_absolute() else spec.root / p


def declares_failure(spec: Any) -> bool:
    """True when the spec says what a failure claim looks like (``failure_regex`` or ``failure_equals``)."""
    return "failure_regex" in spec.claim or "failure_equals" in spec.claim


def _read_claim_file(spec: Any, claim: dict) -> Any:
    path = FsPath(str(claim["file"]))
    path = path if path.is_absolute() else spec.root / path
    value: Any = MISSING
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        if claim.get("field"):
            value = lookup(value, tuple(str(claim["field"]).split(".")))
    except (OSError, ValueError):
        value = MISSING
    return path, value


def evaluate_claim(spec: Any, exit_code: Optional[int], stdout: str) -> tuple:
    """Decide what the agent claimed. Returns (claimed, reason).

    ``claimed`` is True (success), False (failure) or None (no answer). Without
    ``failure_regex`` or ``failure_equals`` in the spec it is never None: whatever
    does not show success counts as failure, as before. With one of them, a run
    that shows neither success nor a declared failure marker gave no answer.
    """
    claim = spec.claim
    parts = []
    ok = True
    if "exit_code" in claim or not claim:
        want = claim.get("exit_code", 0)
        ok = ok and exit_code == want
        parts.append(f"exit code {exit_code}")
    if "stdout_regex" in claim:
        hit = re.search(claim["stdout_regex"], stdout or "", re.MULTILINE) is not None
        ok = ok and hit
        parts.append(f"output {'matches' if hit else 'does not match'} /{claim['stdout_regex']}/")
    if "file" in claim:
        path, value = _read_claim_file(spec, claim)
        hit = value_matches(claim.get("equals", {"$any": True}), value)
        ok = ok and hit
        label = f"{path.name}:{claim['field']}" if claim.get("field") else path.name
        parts.append(f"{label} is {fmt(value, 40)}")
    detail = ", ".join(parts)
    if ok or not declares_failure(spec):
        return ok, detail
    failed = False
    if "failure_regex" in claim:
        failed = failed or re.search(claim["failure_regex"], stdout or "", re.MULTILINE) is not None
    if "failure_equals" in claim:
        _, value = _read_claim_file(spec, claim)
        failed = failed or (value is not MISSING and value_matches(claim["failure_equals"], value))
    if failed:
        return False, detail + ", a failure marker matches"
    return None, detail + ", no success or failure marker matches"


def judge(
    spec: Any,
    before: Snapshot,
    claimed_success: Optional[bool],
    claim_detail: str = "",
    calls_path: Optional[FsPath] = None,
) -> Result:
    """Take the after snapshot (waiting if the spec asks) and evaluate."""
    settle = spec.settle
    if settle["wait"]:
        time.sleep(settle["wait"])
    deadline = time.monotonic() + settle["timeout"]
    while True:
        try:
            after = take_snapshot(spec)
        except ProbeError as exc:
            return unverifiable(spec.name, f"after snapshot failed: {exc}", description=spec.description)
        calls = load_calls(calls_path) if calls_path else None
        result = evaluate(spec, before, after, claimed_success, calls, claim_detail)
        if result.verified or not claimed_success or time.monotonic() >= deadline:
            break
        time.sleep(max(settle["interval"], 0.05))
    if calls_path and calls is None:
        result.warnings.append(
            f"no tool calls were recorded at {calls_path}. "
            "Start the MCP server through `statewitness tap --log <that path> -- <server command>`."
        )
    return result


def run_command(
    spec: Any,
    command: list,
    *,
    echo: bool = True,
    timeout: Optional[float] = None,
    calls: Optional[str] = None,
    env: Optional[dict] = None,
    cwd: Optional[str] = None,
) -> Result:
    """Snapshot, run the agent command, snapshot again, and return the Result."""
    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    log = call_log_path(spec, calls)
    if log is not None:
        try:
            log.unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            return unverifiable(spec.name, f"cannot reset the call log {log}: {exc}")
    try:
        before = take_snapshot(spec)
    except ProbeError as exc:
        return unverifiable(spec.name, f"before snapshot failed: {exc}", description=spec.description)

    child_env = dict(os.environ if env is None else env)
    if log is not None:
        child_env[ENV_LOG] = str(log)
    argv = list(command)
    argv[0] = shutil.which(argv[0]) or argv[0]
    t0 = time.monotonic()
    try:
        proc = subprocess.Popen(
            argv,
            stdout=subprocess.PIPE,
            env=child_env,
            cwd=cwd,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError as exc:
        return unverifiable(spec.name, f"cannot start the command: {exc}", command=list(command))

    captured: list = []
    size = [0]

    def reader() -> None:
        for line in proc.stdout:
            if size[0] < MAX_CAPTURE:
                captured.append(line)
                size[0] += len(line)
            if echo:
                try:
                    sys.stdout.write(line)
                    sys.stdout.flush()
                except (OSError, ValueError):
                    pass

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()
    timed_out = False
    try:
        exit_code = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        exit_code = proc.wait()
        timed_out = True
    thread.join(timeout=5)
    duration = round(time.monotonic() - t0, 3)

    if timed_out:
        # A run that never finished gave no answer, if the spec separates "no answer" from "failed".
        claimed = None if declares_failure(spec) else False
        detail = f"timed out after {timeout:g} s"
    else:
        claimed, detail = evaluate_claim(spec, exit_code, "".join(captured))
    result = judge(spec, before, claimed, detail, log)
    result.command = list(command)
    result.agent_exit_code = exit_code
    result.duration_s = duration
    result.started_at = started
    return result
