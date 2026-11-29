# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Hand-written, synthetic hook, skill-listing and slash-command records for the scanner, survey and audit tests.

Builds on ``session_synth.Session``. Every name is invented: hook scripts, skills, agent types, tools,
session ids and text. Nothing comes from a real transcript. The same file is kept in the tests folder of
each package that needs it.
"""

from session_synth import SECRET, Session

__all__ = ["SECRET", "HookSession"]


class HookSession(Session):
    """A synthetic session that can also write hook records, listings and typed slash commands."""

    def _attach(self, att, step=0.01):
        rec = self._base("attachment", step)
        rec["attachment"] = att
        self.lines.append(self._d(rec))

    @staticmethod
    def _name(event, tool):
        return f"{event}:{tool}" if tool else event

    def hook_ok(self, event, tool, command, ms, tool_use_id=None, exit_code=0):
        self._attach({"type": "hook_success", "hookName": self._name(event, tool), "toolUseID": tool_use_id or f"hk-{self.n}",
                      "hookEvent": event, "content": "", "stdout": "", "stderr": "", "exitCode": exit_code,
                      "command": command, "durationMs": ms})

    def hook_cancelled(self, event, tool, command, ms, timed_out=True, timeout_ms=10000, tool_use_id=None):
        att = {"type": "hook_cancelled", "hookName": self._name(event, tool), "toolUseID": tool_use_id or f"hk-{self.n}",
               "hookEvent": event, "durationMs": ms, "timedOut": timed_out, "timeoutMs": timeout_ms}
        if command is not None:
            att["command"] = command
        self._attach(att)

    def hook_error(self, event, tool, command, exit_code, stderr, ms=100, tool_use_id=None, stdout=""):
        self._attach({"type": "hook_non_blocking_error", "hookName": self._name(event, tool), "toolUseID": tool_use_id or f"hk-{self.n}",
                      "hookEvent": event, "stderr": stderr, "stdout": stdout, "exitCode": exit_code, "command": command,
                      "durationMs": ms})

    def stop_summary(self, infos, errors=0):
        """``infos`` is a list of (command, duration_ms or None); one stop_hook_summary system record."""
        rec = self._base("system", 0.5)
        rec.update({"subtype": "stop_hook_summary", "hookCount": len(infos),
                    "hookInfos": [{"command": c, "durationMs": d} for c, d in infos],
                    "hookErrors": [f"synthetic hook error {SECRET}"] * errors, "hookAdditionalContext": [],
                    "preventedContinuation": False, "stopReason": "", "hasOutput": False, "level": "suggestion", "toolUseID": f"stop-{self.n}"})
        self.lines.append(self._d(rec))

    def skill_listing(self, names, described=True, initial=True, continuation=False):
        """A skill_listing attachment. Lines are ``- name: description`` or, when ``described`` is False, a bare ``- name``."""
        lines = []
        for n in names:
            lines.append(f"- {n}: synthetic description of {n}" if described else f"- {n}")
            if continuation:
                lines.append("  (continuation line of the previous skill)")
        self._attach({"type": "skill_listing", "content": "\n".join(lines), "skillCount": len(names), "isInitial": initial,
                      "names": list(names)})

    def agent_listing(self, types, builtin=(), removed=(), initial=True):
        self._attach({"type": "agent_listing_delta", "addedTypes": list(types),
                      "addedLines": [f"- {t}: synthetic agent type description" for t in types], "builtInTypes": list(builtin),
                      "removedTypes": list(removed), "isInitial": initial})

    def typed_command(self, name):
        """The user typed ``/name``: a plain user record holding a command-name tag."""
        rec = self._base("user", 0.5)
        rec["message"] = {"role": "user", "content": f"<command-message>{name}</command-message>\n<command-name>/{name}</command-name>"}
        self.lines.append(self._d(rec))
        self.parent = rec["uuid"]

    def prompt(self, text="hello"):
        rec = self._base("user", 0.5)
        rec["message"] = {"role": "user", "content": text}
        self.lines.append(self._d(rec))
        self.parent = rec["uuid"]


BLOCK_TEXT = "PreToolUse:Bash hook error: [pwsh -File C:\\synthetic\\hooks\\guard-demo.ps1]: BLOCKED by guard-demo hook: not allowed"
