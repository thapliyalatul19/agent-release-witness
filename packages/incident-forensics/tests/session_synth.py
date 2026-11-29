# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Hand-written, synthetic Claude Code session transcripts for the scanner, survey and audit tests.

Every name here is invented: tool, server and hook names, session ids and text. Nothing comes from a
real transcript. The same file is kept in the tests folder of each package that needs it.
"""

import json
from pathlib import Path

SECRET = "SYNTH-SECRET-VALUE-4417"  # appears only in arguments and result text; no report may print it


class Session:
    """Builds one transcript file line by line, with stable fake ids and one-second steps."""

    def __init__(self, sid, entry="cli", start=0, day="2026-03-10", compact=True):
        self.compact = compact
        self.sid = sid
        self.entry = entry
        self.day = day
        self.t = start
        self.n = 0
        self.lines = []
        self.parent = None

    def _d(self, obj):
        """Claude Code writes compact JSON; ``compact=False`` writes the spaced form to test the reader's fallback."""
        return json.dumps(obj, separators=(",", ":")) if self.compact else json.dumps(obj)

    def _ts(self, step=1.0):
        self.t += step
        total = self.t
        h, rest = divmod(int(total), 3600)
        m, s = divmod(rest, 60)
        ms = int(round((total - int(total)) * 1000))
        return f"{self.day}T{h % 24:02d}:{m:02d}:{s:02d}.{ms:03d}Z"

    def _base(self, kind, step=1.0):
        self.n += 1
        return {"parentUuid": self.parent, "isSidechain": False, "type": kind, "uuid": f"u-{self.sid}-{self.n}",
                "timestamp": self._ts(step), "userType": "external", "entrypoint": self.entry,
                "cwd": "/synthetic/cwd", "sessionId": self.sid, "version": "9.9.9"}

    def raw(self, text):
        self.lines.append(text)

    def blob(self):
        self.raw(self._d({"type": "api-request-blob", "sessionId": self.sid, "blob": "x" * 50}))

    def shape(self, tools, sh="h1"):
        self.raw(self._d({"type": "api-request-shape", "sessionId": self.sid, "shapeHash": sh,
                             "timestamp": self._ts(0.01), "version": "9.9.9",
                             "shape": {"system": [], "tools": [{"name": n, "description": "d", "input_schema": {"type": "object"}}
                                                               for n in tools]}}))

    def deferred_delta(self, added, removed=()):
        rec = self._base("attachment", 0.01)
        rec["attachment"] = {"type": "deferred_tools_delta", "addedNames": list(added),
                             "addedLines": [f"{n} - synthetic listing line" for n in added], "removedNames": list(removed)}
        self.lines.append(self._d(rec))

    def deferred_record(self, names):
        rec = self._base("attachment", 0.01)
        rec["attachment"] = {"type": "deferred_tools_record",
                             "entries": [{"name": n, "description": "d", "input_schema": {"type": "object"}, "defer_loading": True}
                                         for n in names]}
        self.lines.append(self._d(rec))

    def stop_block(self, command="pwsh -File C:\\synthetic\\hooks\\stop-gate-demo.ps1", event="Stop"):
        rec = self._base("attachment", 0.01)
        rec["attachment"] = {"type": "hook_blocking_error", "hookName": "Stop", "toolUseID": f"stop-{self.n}", "hookEvent": event,
                             "blockingError": {"blockingError": f"do not stop yet {SECRET}", "command": command}}
        self.lines.append(self._d(rec))

    def call(self, calls, usage=(10, 0, 0), mid=None, step=1.0):
        """One assistant message with tool_use blocks: calls = [(tool_use_id, name, input_dict)]."""
        rec = self._base("assistant", step)
        mid = mid or f"msg-{self.sid}-{self.n}"
        rec["requestId"] = f"req-{mid}"
        rec["message"] = {"id": mid, "role": "assistant", "model": "synthetic-model",
                          "content": [{"type": "tool_use", "id": i, "name": n, "input": inp} for i, n, inp in calls],
                          "usage": {"input_tokens": usage[0], "cache_read_input_tokens": usage[1],
                                    "cache_creation_input_tokens": usage[2], "output_tokens": 5}}
        self.lines.append(self._d(rec))
        self.parent = rec["uuid"]

    def text(self, usage=(10, 0, 0), step=1.0):
        rec = self._base("assistant", step)
        rec["message"] = {"id": f"msg-{self.sid}-{self.n}", "role": "assistant", "model": "synthetic-model",
                          "content": [{"type": "text", "text": "ok"}],
                          "usage": {"input_tokens": usage[0], "cache_read_input_tokens": usage[1],
                                    "cache_creation_input_tokens": usage[2], "output_tokens": 5}}
        self.lines.append(self._d(rec))

    def result(self, tool_id, error=None, decision=None, step=0.5):
        """A tool_result. ``error`` is the result text for an error, or None for success."""
        rec = self._base("user", step)
        block = {"type": "tool_result", "tool_use_id": tool_id, "content": error if error is not None else "fine"}
        if error is not None:
            block["is_error"] = True
        else:
            block["is_error"] = False
        rec["message"] = {"role": "user", "content": [block]}
        if decision is not None:
            rec["permissionDecision"] = decision
        self.lines.append(self._d(rec))
        self.parent = rec["uuid"]

    def write(self, path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(self.lines) + "\n", encoding="utf-8")
        return path


HOOK_DECISION = {"decision": "reject", "reasonType": "hook", "source": "hook"}
CONFIG_DECISION = {"decision": "reject", "source": "config"}
ACCEPT_DECISION = {"decision": "accept", "reasonType": "hook", "source": "hook"}


def build_estate(root, compact=True):
    """A small estate: two projects, one with a sub-agent file. Returns a dict of the paths written."""
    root = Path(root)
    out = {}
    # Session A: interactive, holds eager tools and two MCP servers, hits every error class, retries.
    a = Session("sess-aaaa", entry="claude-vscode", day="2026-03-10", compact=compact)
    a.shape(["Bash", "Read", "Edit", "mcp__srvone__alpha"], sh="h1")
    a.shape(["Bash", "Read", "Edit", "mcp__srvone__alpha"], sh="h1")  # same shape again: must be read once
    a.deferred_delta(["mcp__srvone__beta", "mcp__srvtwo__gamma", "mcp__srvtwo__delta"])
    a.blob()
    a.call([("a1", "Bash", {"command": f"rm -rf /tmp/{SECRET}"})])
    a.result("a1", "PreToolUse:Bash hook error: [pwsh -File C:\\synthetic\\hooks\\guard-demo.ps1]: BLOCKED by guard-demo hook: no",
             HOOK_DECISION)
    a.call([("a2", "Bash", {"command": f"rm -rf /tmp/{SECRET} --force"})])  # close variant of a1, a later message
    a.result("a2", "The user doesn't want to proceed with this tool use. The tool use was rejected", CONFIG_DECISION)
    a.call([("a3", "Bash", {"command": f"rm -rf /tmp/{SECRET} --force"}), ("a4", "Bash", {"command": f"rm -rf /tmp/{SECRET} --force"})],
           mid="msg-siblings")  # a3 identical to a2; a4 is its sibling in the same message
    a.result("a3", "Exit code 1 something failed 12345", ACCEPT_DECISION)
    a.result("a4", "fine-but-error: Exit code 2 failed")
    a.call([("a5", "NoSuchTool", {})])
    a.result("a5", "<tool_use_error>Error: No such tool available: NoSuchTool</tool_use_error>")
    a.call([("a6", "Read", {"file_path": "/synthetic/x"})])
    a.result("a6", "Something nobody has a rule for")
    a.call([("a7", "mcp__srvone__alpha", {"q": 1})])
    a.result("a7", None)
    a.call([("a8", "Bash", {"command": "echo hi"})])
    a.result("a8", "[Request interrupted by user for tool use]")
    a.stop_block()
    a.text(usage=(100, 4000, 50))
    a.stop_block(event="PreToolUse")  # not a Stop block
    out["a"] = a.write(root / "proj-main" / "sess-aaaa.jsonl")

    # Sub-agent file of session A: holds a short list, calls one MCP tool of server two.
    sub = Session("sess-aaaa", entry="claude-vscode", day="2026-03-10", start=100, compact=compact)
    sub.shape(["Read", "mcp__srvtwo__gamma"], sh="h2")
    sub.call([("s1", "mcp__srvtwo__gamma", {"k": SECRET})])
    sub.result("s1", None)
    sub.call([("s2", "Read", {"file_path": "/synthetic/y"})])
    sub.result("s2", "Request interrupted by user")
    out["sub"] = sub.write(root / "proj-main" / "sess-aaaa" / "subagents" / "agent-sub1.jsonl")

    # Session B: a headless worker in another project with a short list and no MCP call.
    b = Session("sess-bbbb", entry="sdk-cli", day="2026-03-11", compact=compact)
    b.shape(["Bash", "Read"], sh="h3")
    b.call([("b1", "Bash", {"command": "ls"})])
    b.result("b1", None)
    b.call([("b2", "Bash", {"command": "ls /nope"})])
    b.result("b2", "Exit code 2 ls: cannot access")
    out["b"] = b.write(root / "proj-worker" / "sess-bbbb.jsonl")

    # Session C: no tool list at all (a missing measurement).
    c = Session("sess-cccc", entry="sdk-cli", day="2026-03-12", compact=compact)
    c.call([("c1", "Bash", {"command": "pwd"})])
    c.result("c1", None)
    out["c"] = c.write(root / "proj-worker" / "sess-cccc.jsonl")
    return out
