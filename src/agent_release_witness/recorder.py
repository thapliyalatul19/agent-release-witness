# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""One recorder for MCP servers that speak over stdio.

``arw record --out DIR -- <server command>`` starts the real server, forwards
every byte in both directions unchanged, and appends versioned NDJSON to
``DIR/events.ndjson``. ``statewitness tap`` and ``grantwitness tap`` are thin
wrappers over the same code.

Every record carries ``format``, ``run``, ``seq``, ``ts`` and ``kind``:

    session_start   server command, whether argument values are kept
    catalog         the full tools/list reply, input schemas included
    call_request    one tools/call request, written BEFORE it is forwarded
    call_result     its reply: ok, is_error, error text, result preview, duration
    capture_error   a stream line the recorder could not read
    session_end     exit code, calls, unanswered calls, lost writes

Capture loss is visible. ``seq`` is taken before a write is tried and never
reused, so a failed write leaves a gap. A session with no ``session_end`` was
cut off. The reader (``agent_release_witness.events``) reports both.

The recorder never edits, delays or drops a message. If logging fails the
agent keeps working, and the failure is counted, not hidden.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

FORMAT = "arw-events/1"
EVENTS_NAME = "events.ndjson"
PREVIEW = 500
CHUNK = 65536
MAX_CAPTURE_ERRORS = 20  # records written per session; every error is still counted


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _result_text(result: Any) -> str:
    """Flatten an MCP tool result into short text."""
    if not isinstance(result, dict):
        return json.dumps(result, default=str)[:PREVIEW]
    parts = []
    for item in result.get("content") or []:
        if isinstance(item, dict) and isinstance(item.get("text"), str):
            parts.append(_compact(item["text"]))
    if not parts and result.get("structuredContent") is not None:
        parts.append(json.dumps(result["structuredContent"], default=str))
    return " ".join(parts).strip()[:PREVIEW]


def _compact(text: str) -> str:
    """Pretty-printed JSON becomes one line; any other text is kept as it is."""
    stripped = text.strip()
    if stripped[:1] in ("{", "["):
        try:
            return json.dumps(json.loads(stripped), ensure_ascii=False)
        except ValueError:
            pass
    return text


class Recorder:
    """Pairs ``tools/call`` requests with replies and writes the event log."""

    def __init__(
        self,
        log_path: Path,
        keep_arguments: bool = True,
        server_command: Optional[list] = None,
        run_id: Optional[str] = None,
    ):
        self.log_path = Path(log_path)
        self.keep_arguments = keep_arguments
        self.run_id = run_id or uuid.uuid4().hex[:12]
        self.pending: dict = {}
        self.lists: set = set()
        self.lock = threading.RLock()
        self.seq = 0
        self.calls = 0
        self.lost = 0  # records that could not be written
        self.stream_errors = 0  # stream lines that could not be read
        self.closed = False
        self._fh: Any = None
        self._warned = False
        command = [str(part) for part in (server_command or [])]
        if not keep_arguments:
            command = [Path(command[0]).name] if command else []  # arguments can hold secrets
        self._emit(
            "session_start",
            server_command=command,
            server_command_redacted=not keep_arguments,
            arguments_kept=keep_arguments,
        )

    # -- writing ---------------------------------------------------------------

    def _append(self, data: bytes) -> None:
        if self._fh is None:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            self._fh = open(self.log_path, "ab", buffering=0)
        view = memoryview(data)
        while view:
            view = view[self._fh.write(view):]

    def _emit(self, kind: str, **fields: Any) -> bool:
        """Write one record. The sequence number is spent even when the write fails."""
        with self.lock:
            self.seq += 1
            record = {"format": FORMAT, "run": self.run_id, "seq": self.seq, "ts": _now(), "kind": kind}
            record.update(fields)
            try:
                self._append(json.dumps(record, ensure_ascii=False, default=str).encode("utf-8") + b"\n")
                return True
            except Exception as exc:  # logging must never stop the agent
                self.lost += 1
                if self._fh is not None:
                    try:
                        self._fh.close()
                    except Exception:
                        pass
                    self._fh = None
                if not self._warned:
                    self._warned = True
                    try:
                        sys.stderr.write(f"arw record: cannot write {self.log_path}: {exc}. The session will be marked incomplete.\n")
                        sys.stderr.flush()
                    except Exception:
                        pass
                return False

    # -- reading the stream ----------------------------------------------------

    def _messages(self, line: bytes, side: str) -> list:
        try:
            data = json.loads(line)
        except (ValueError, UnicodeDecodeError):
            data = None
        if isinstance(data, list) and all(isinstance(m, dict) for m in data):
            return data
        if isinstance(data, dict):
            return [data]
        self._stream_error(side, "a line is not a JSON-RPC message")
        return []

    def _stream_error(self, side: str, reason: str) -> None:
        with self.lock:
            self.stream_errors += 1
            if self.stream_errors <= MAX_CAPTURE_ERRORS:
                self._emit("capture_error", side=side, reason=reason)

    def client_line(self, line: bytes) -> None:
        for msg in self._messages(line, "client"):
            if "id" not in msg:
                continue
            key = json.dumps(msg["id"])
            if msg.get("method") == "tools/call":
                params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
                arguments = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
                if not self.keep_arguments:
                    arguments = {name: None for name in arguments}
                with self.lock:
                    self.calls += 1
                    call_id = f"c{self.calls}"
                    self.pending[key] = {
                        "call_id": call_id,
                        "tool": params.get("name"),
                        "t0": time.monotonic(),
                    }
                    self._emit(
                        "call_request",
                        call_id=call_id,
                        tool=params.get("name"),
                        arguments=arguments,
                        arguments_redacted=not self.keep_arguments,
                    )
            elif msg.get("method") == "tools/list":
                with self.lock:
                    self.lists.add(key)

    def server_line(self, line: bytes) -> None:
        for msg in self._messages(line, "server"):
            if "method" in msg or "id" not in msg:
                continue
            key = json.dumps(msg["id"])
            with self.lock:
                req = self.pending.pop(key, None)
                listed = key in self.lists
                self.lists.discard(key)
            result = msg.get("result")
            if listed and isinstance(result, dict) and isinstance(result.get("tools"), list):
                tools = [t for t in result["tools"] if isinstance(t, dict) and isinstance(t.get("name"), str)]
                self._emit("catalog", tools=tools)
            if req is None:
                continue
            fields: dict = {
                "call_id": req["call_id"],
                "tool": req["tool"],
                "duration_ms": round((time.monotonic() - req["t0"]) * 1000, 1),
            }
            if "error" in msg:
                err = msg["error"] if isinstance(msg["error"], dict) else {"message": str(msg["error"])}
                fields.update(ok=False, is_error=False, rpc_error=True,
                              error=str(err.get("message", "protocol error")), result=None)
            else:
                failed = isinstance(result, dict) and bool(result.get("isError"))
                text = _result_text(result)
                fields.update(ok=not failed, is_error=failed, rpc_error=False,
                              error=(text or "tool reported an error") if failed else None,
                              result=text if self.keep_arguments else None)
                if not self.keep_arguments:
                    fields["result_redacted"] = True
            self._emit("call_result", **fields)

    def close(self, exit_code: Optional[int] = None) -> None:
        """Answer for calls that never got a reply, then write the end record."""
        with self.lock:
            if self.closed:
                return
            self.closed = True
            leftovers, self.pending = list(self.pending.values()), {}
        for req in leftovers:
            self._emit(
                "call_result",
                call_id=req["call_id"],
                tool=req["tool"],
                duration_ms=round((time.monotonic() - req["t0"]) * 1000, 1),
                ok=False,
                is_error=False,
                rpc_error=False,
                error="no response before the server stopped",
                result=None,
                incomplete=True,
            )
        self._emit(
            "session_end",
            exit_code=exit_code,
            calls=self.calls,
            unanswered=len(leftovers),
            lost_records=self.lost,
            stream_errors=self.stream_errors,
        )
        with self.lock:
            if self._fh is not None:
                try:
                    self._fh.close()
                except Exception:
                    pass
                self._fh = None


# -- the proxy -------------------------------------------------------------------


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view):]


def _pump(read: Callable, out_fd: int, observe: Callable, on_eof: Callable, write: Optional[Callable] = None) -> None:
    """Hand complete lines to the recorder, then forward the raw bytes.

    The recorder sees a request before the server does. A fast server answers
    within microseconds, and its reply must find the request already on file.
    """
    write = write or _write_all
    buf = b""
    try:
        while True:
            chunk = read()
            if not chunk:
                break
            buf += chunk
            *lines, buf = buf.split(b"\n")
            for line in lines:
                if line.strip():
                    try:
                        observe(line)
                    except Exception:
                        pass  # recording must never break the stream
            write(out_fd, chunk)
        if buf.strip():
            try:
                observe(buf)
            except Exception:
                pass
    except (OSError, ValueError):
        pass
    finally:
        on_eof()


def run_recorder(
    server_cmd: list,
    log_path: Path,
    keep_arguments: bool = True,
    label: str = "arw record",
    pump: Optional[Callable] = None,
) -> int:
    """Run the server behind the recorder. Returns the server's exit code."""
    pump = pump or _pump
    try:
        proc = subprocess.Popen(server_cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0)
    except OSError as exc:
        sys.stderr.write(f"{label}: cannot start server: {exc}\n")
        return 127
    recorder = Recorder(Path(log_path), keep_arguments, server_cmd)

    def stop(*_: Any) -> None:
        try:
            proc.terminate()
        except OSError:
            pass

    for name in ("SIGTERM", "SIGINT", "SIGBREAK"):
        if hasattr(signal, name):
            try:
                signal.signal(getattr(signal, name), stop)
            except (ValueError, OSError):
                pass

    in_fd, out_fd = sys.stdin.fileno(), sys.stdout.fileno()

    def close_server_stdin() -> None:
        try:
            proc.stdin.close()
        except OSError:
            pass

    def client_to_server() -> None:
        pump(lambda: os.read(in_fd, CHUNK), proc.stdin.fileno(), recorder.client_line, close_server_stdin)

    def server_to_client() -> None:
        pump(lambda: proc.stdout.read(CHUNK), out_fd, recorder.server_line, lambda: None)

    threading.Thread(target=client_to_server, daemon=True).start()
    out_thread = threading.Thread(target=server_to_client, daemon=True)
    out_thread.start()
    try:
        code = proc.wait()
    except KeyboardInterrupt:
        stop()
        code = proc.wait()
    out_thread.join(timeout=5)
    recorder.close(code)
    return code
