# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Hand-written, synthetic session transcripts for the claim check tests.

Every name, command, path and sentence here is invented. Nothing comes from a real transcript.
"""
import json
from pathlib import Path


class Claude:
    """One Claude Code style transcript file, built line by line with one-second steps."""

    def __init__(self, sid="s-0001", day="2026-03-10", sidechain=False):
        self.sid, self.day, self.t, self.n, self.sidechain = sid, day, 0, 0, sidechain
        self.lines = []

    def _ts(self):
        self.t += 1
        h, rest = divmod(self.t, 3600)
        m, s = divmod(rest, 60)
        return f"{self.day}T{h % 24:02d}:{m:02d}:{s:02d}.000Z"

    def _rec(self, kind, message):
        self.n += 1
        rec = {"parentUuid": None, "isSidechain": self.sidechain, "type": kind, "message": message,
               "uuid": f"u-{self.sid}-{self.n}", "timestamp": self._ts(), "sessionId": self.sid}
        self.lines.append(json.dumps(rec, separators=(",", ":")))

    def user(self, text="please do the work"):
        self._rec("user", {"role": "user", "content": text})
        return self

    def say(self, text, mid=None, model="synthetic-model", synthetic=False):
        self.n += 0
        self._rec("assistant", {"id": mid or f"m{self.n}", "role": "assistant", "model": "<synthetic>" if synthetic else model,
                                 "content": [{"type": "text", "text": text}]})
        return self

    def use(self, tid, name, **inp):
        self._rec("assistant", {"id": f"m-{tid}", "role": "assistant", "model": "synthetic-model",
                                 "content": [{"type": "tool_use", "id": tid, "name": name, "input": inp}]})
        return self

    def result(self, tid, text, error=False):
        block = {"type": "tool_result", "tool_use_id": tid, "content": text}
        if error:
            block["is_error"] = True
        self._rec("user", {"role": "user", "content": [block]})
        return self

    def shell(self, tid, command, out="", code=0, tool="Bash"):
        """A shell call and its result. A nonzero code is an error result that starts with 'Exit code N'."""
        self.use(tid, tool, command=command)
        if code:
            self.result(tid, f"Exit code {code}\n{out}", error=True)
        else:
            self.result(tid, out)
        return self

    def write_file(self, tid, path, ok=True):
        self.use(tid, "Write", file_path=path, content="x")
        if ok:
            self.result(tid, f"File created successfully at: {path}")
        else:
            self.result(tid, "Error writing file", error=True)
        return self

    def save(self, folder, name=None):
        path = Path(folder) / (name or f"{self.sid}.jsonl")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(("\n".join(self.lines) + "\n").encode("utf-8"))
        return path


class Codex:
    """One Codex rollout: command and file-change items with exit codes, and a task_complete final message."""

    def __init__(self, sid="c-0001", day="2026-03-10"):
        self.sid, self.day, self.t, self.lines = sid, day, 0, []
        self._add("session_meta", {"id": sid, "cli_version": "0.169.0", "originator": "synthetic"})

    def _ts(self):
        self.t += 1
        h, rest = divmod(self.t, 3600)
        m, s = divmod(rest, 60)
        return f"{self.day}T{h % 24:02d}:{m:02d}:{s:02d}.000Z"

    def _add(self, kind, payload):
        self.lines.append(json.dumps({"timestamp": self._ts(), "type": kind, "payload": payload}, separators=(",", ":")))

    def command(self, command, out="", code=0):
        self._add("event_msg", {"type": "item_completed", "item": {
            "type": "CommandExecution", "id": f"exec-{len(self.lines)}", "command": ["pwsh.exe", "-Command", command],
            "status": "completed" if code == 0 else "failed", "exit_code": code, "aggregated_output": out}})
        return self

    def change(self, path, status="completed"):
        self._add("event_msg", {"type": "item_completed", "item": {
            "type": "FileChange", "id": f"fc-{len(self.lines)}", "changes": {path: {"type": "update"}}, "status": status}})
        return self

    def finish(self, text):
        self._add("event_msg", {"type": "task_complete", "turn_id": "t1", "last_agent_message": text})
        return self

    def save(self, folder, name=None):
        path = Path(folder) / (name or f"rollout-{self.day}T00-00-00-{self.sid}.jsonl")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(("\n".join(self.lines) + "\n").encode("utf-8"))
        return path
