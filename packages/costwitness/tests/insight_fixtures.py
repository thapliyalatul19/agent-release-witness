# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Hand-written synthetic Claude Code transcripts for the session-insight tests.

Every id, name, command, prompt and result text here is invented. Times are explicit seconds after the
start of a fixed synthetic day, so a test can say exactly how long a gap or a tool call was.
"""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

PROMPT_MARKER = "SYNTH-PROMPT-TEXT-5521"
COMMAND_MARKER = "SYNTH-COMMAND-TEXT-5522"
ARGUMENT_MARKER = "SYNTH-ARGUMENT-TEXT-5523"
RESULT_MARKER = "SYNTH-RESULT-TEXT-5524"
ALL_MARKERS = (PROMPT_MARKER, COMMAND_MARKER, ARGUMENT_MARKER, RESULT_MARKER)
_ORIGIN = datetime(2026, 3, 10, tzinfo=timezone.utc)


def stamp(seconds):
    return (_ORIGIN + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%S.") + f"{int(round((seconds % 1) * 1000)):03d}Z"


class Session:
    """One transcript file. Records are compact JSON, one per line, like the real files."""

    def __init__(self, sid, *, entry="cli", sidechain=False, agent=None):
        self.sid, self.entry, self.sidechain, self.agent = sid, entry, sidechain, agent
        self.lines = []
        self.n = 0

    def _base(self, kind, sec):
        self.n += 1
        record = {"parentUuid": None, "isSidechain": self.sidechain, "type": kind, "uuid": f"{self.sid}-{self.n}",
                  "timestamp": stamp(sec), "entrypoint": self.entry, "sessionId": self.sid, "version": "9.9.9"}
        if self.agent:
            record["agentId"] = self.agent
        return record

    def _put(self, record):
        self.lines.append(json.dumps(record, separators=(",", ":")))

    def raw(self, text):
        self.lines.append(text)

    def prompt(self, sec):
        record = self._base("user", sec)
        record["message"] = {"role": "user", "content": PROMPT_MARKER}
        self._put(record)

    def attach(self, sec, kind, chars=0, **fields):
        record = self._base("attachment", sec)
        record["attachment"] = {"type": kind, **fields}
        if chars:
            record["rendered"] = [{"content": "x" * chars}]
        self._put(record)

    def snapshot(self, sec):
        self._put({"type": "file-history-snapshot", "messageId": "m", "snapshot": {"messageId": "m", "trackedFileBackups": {}, "timestamp": stamp(sec)}})

    def shape(self, sec, tool_count=3):
        self._put({"type": "api-request-shape", "sessionId": self.sid, "shapeHash": "h1", "timestamp": stamp(sec),
                   "shape": {"system": ["s" * 400], "tools": [{"name": f"t{i}", "description": "d" * 100} for i in range(tool_count)]}})

    def blob(self):
        self._put({"type": "api-request-blob", "sessionId": self.sid, "blob": "b" * 40})

    def compact_boundary(self, sec, pre=300000, post=40000):
        record = self._base("system", sec)
        record.update({"subtype": "compact_boundary", "compactMetadata": {"trigger": "auto", "preTokens": pre, "postTokens": post}})
        self._put(record)

    def compact_summary(self, sec):
        record = self._base("user", sec)
        record.update({"isCompactSummary": True, "message": {"role": "user", "content": "summary of earlier work"}})
        self._put(record)

    def call(self, sec, mid, *, plain=2, write=0, read=0, out=5, split=None, model="model-a", tools=(), text=None, stop=None):
        """One model call. ``split`` is (5-minute, 1-hour) cache-write tokens; None records no split. ``tools`` are
        dicts with id, name and an input dict."""
        record = self._base("assistant", sec)
        content = [{"type": "tool_use", "id": t["id"], "name": t["name"], "input": t.get("input", {})} for t in tools]
        if text is not None:
            content.append({"type": "text", "text": text})
        usage = {"input_tokens": plain, "cache_creation_input_tokens": write, "cache_read_input_tokens": read, "output_tokens": out}
        if split is not None:
            usage["cache_creation"] = {"ephemeral_5m_input_tokens": split[0], "ephemeral_1h_input_tokens": split[1]}
        record["message"] = {"id": mid, "model": model, "role": "assistant", "content": content or [{"type": "text", "text": ""}],
                             "stop_reason": stop, "usage": usage}
        self._put(record)

    def result(self, sec, tool_id, chars=10, *, error=False, prefix="", tool_use_result=None):
        record = self._base("user", sec)
        body = prefix + RESULT_MARKER
        body = body + "r" * max(0, chars - len(body)) if chars >= len(body) else body[:chars]
        record["message"] = {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tool_id, "content": body, "is_error": error}]}
        if tool_use_result is not None:
            record["toolUseResult"] = tool_use_result
        self._put(record)

    def write(self, directory, *, name=None):
        path = Path(directory) / (name or f"{self.sid}.jsonl")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(("\n".join(self.lines) + "\n").encode("utf-8"))
        return path


def tool(tool_id, name="Bash", **input_):
    return {"id": tool_id, "name": name, "input": input_}


def sid(n):
    return f"{n:08d}-0000-0000-0000-000000000000"
