# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Reader for Claude Code session transcripts (one JSON Lines file per session).

Shape read (checked against Claude Code 2.1.x transcripts):

* ``assistant`` records carry ``message.id``, ``message.model``, ``message.usage``
  (``input_tokens``, ``output_tokens``, ``cache_creation_input_tokens``,
  ``cache_read_input_tokens``) and ``message.content`` blocks, including
  ``tool_use`` blocks. A streamed message is written as several lines, one per
  content block, all with the same message id and the same usage.
* ``user`` records carry ``tool_result`` blocks with ``tool_use_id`` and ``is_error``.
* Sub-agent work is written to ``<session-id>/subagents/*.jsonl`` next to the
  session file, with ``isSidechain`` true. Older builds wrote sidechain records
  into the session file itself. Both are read.
* A sub-agent or the ``advisor`` feature can bill another model inside one
  message: ``usage.iterations`` entries of type ``advisor_message`` become
  separate model calls of kind ``advisor``. The top-level usage does not
  include them.

Plain input here EXCLUDES cache traffic: the three counters are added together
only when a total is asked for, and ``accounting`` records which rule applies.
"""

from __future__ import annotations

from pathlib import Path
from typing import Dict, Optional

from .common import assign_tool_attempts, finish_interval, read_jsonl
from .model import (INPUT_EXCLUDES_CACHE, ModelCall, Provenance, RunRecord, ToolCall,
                    TraceFormatError, clean_label, count, iso_to_ns)

FORMAT = "claude-code-session"
_RECORD_TYPES = {"user", "assistant", "attachment", "system", "queue-operation",
                 "file-history-snapshot", "last-prompt", "ai-title", "custom-title",
                 "agent-name", "mode", "summary", "cost-state", "progress"}


def looks_like_session(records) -> Optional[str]:
    """Return the version field seen (or ``""`` when none) if these records are a session transcript."""
    seen, version = False, ""
    for _, record in records:
        if "resourceSpans" in record or record.get("type") == "session_meta":
            return None
        if isinstance(record.get("sessionId"), str) and record.get("type") in _RECORD_TYPES:
            seen = True
            if not version and isinstance(record.get("version"), str):
                version = clean_label(record["version"], 32) or ""
    return version if seen else None


class _Builder:
    def __init__(self, source_name: str):
        self.source_name = source_name
        self.calls: Dict[str, dict] = {}
        self.tools: Dict[str, dict] = {}
        self.results: Dict[str, tuple] = {}
        self.uuid_ts: Dict[str, int] = {}
        self.versions: list = []
        self.session_id: Optional[str] = None
        self.stamps: list = []
        self.excluded: Dict[str, int] = {}
        self.records_seen = 0

    def add_file(self, records, file_label: str, sidechain_file: bool, agent_default: Optional[str]):
        for _, record in records:
            ts = iso_to_ns(record.get("timestamp"))
            uid = record.get("uuid")
            if isinstance(uid, str) and ts is not None:
                self.uuid_ts[uid] = ts
        for line, record in records:
            kind = record.get("type")
            ts = iso_to_ns(record.get("timestamp"))
            version = clean_label(record.get("version"), 32)
            if version and version not in self.versions:
                self.versions.append(version)
            if self.session_id is None and isinstance(record.get("sessionId"), str):
                self.session_id = record["sessionId"]
            if kind not in ("assistant", "user"):
                continue
            self.records_seen += 1
            if ts is not None:
                self.stamps.append(ts)
            sidechain = bool(record.get("isSidechain")) or sidechain_file
            agent = clean_label(record.get("agentId"), 40) or agent_default
            message = record.get("message")
            if not isinstance(message, dict):
                continue
            if kind == "assistant":
                self._assistant(line, record, message, ts, file_label, sidechain, agent)
            else:
                self._user(line, message, ts)

    def _assistant(self, line, record, message, ts, file_label, sidechain, agent):
        if message.get("model") == "<synthetic>" or record.get("isApiErrorMessage"):
            self.excluded["api_error_or_synthetic_messages"] = \
                self.excluded.get("api_error_or_synthetic_messages", 0) + 1
            return
        request_id = record.get("requestId")
        mid = message.get("id")
        if not isinstance(mid, str) or not mid:
            mid = f"request:{request_id}" if isinstance(request_id, str) and request_id else f"{file_label}:{line}"
        entry = self.calls.get(mid)
        if entry is None:
            entry = {"mid": mid, "model": None, "lines": [], "first_ts": ts, "last_ts": ts,
                     "parent": record.get("parentUuid"), "usages": [], "file": file_label,
                     "sidechain": sidechain, "agent": agent}
            self.calls[mid] = entry
        entry["lines"].append(line)
        if ts is not None:
            entry["last_ts"] = ts if entry["last_ts"] is None else max(entry["last_ts"], ts)
            entry["first_ts"] = ts if entry["first_ts"] is None else min(entry["first_ts"], ts)
        if entry["model"] is None:
            entry["model"] = clean_label(message.get("model"), 80)
        usage = message.get("usage")
        entry["usages"].append((line, usage if isinstance(usage, dict) else None))
        content = message.get("content")
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    tool_id = block.get("id")
                    if isinstance(tool_id, str) and tool_id and tool_id not in self.tools:
                        self.tools[tool_id] = {"id": tool_id, "name": clean_label(block.get("name"), 120),
                                               "ts": ts, "line": line, "file": file_label,
                                               "sidechain": sidechain, "agent": agent}

    def _user(self, line, message, ts):
        content = message.get("content")
        if not isinstance(content, list):
            return
        for block in content:
            if isinstance(block, dict) and block.get("type") == "tool_result":
                tool_id = block.get("tool_use_id")
                if isinstance(tool_id, str) and tool_id not in self.results:
                    flag = block.get("is_error")
                    self.results[tool_id] = (ts, flag if isinstance(flag, bool) else None, line)

    def model_calls(self):
        out = []
        for entry in self.calls.values():
            line_nos = tuple(entry["lines"])
            notes = []
            usages = [(ln, u) for ln, u in entry["usages"] if u is not None]
            chosen = None
            if usages:
                # Count usage once per message id: take the line that reports the most output.
                chosen = max(usages, key=lambda item: (count(item[1].get("output_tokens")) or 0, item[0]))[1]
                if len({repr(sorted((k, repr(v)) for k, v in u.items())) for _, u in usages}) > 1:
                    notes.append("usage differed between lines of one message; the line with the most output was used")
                if len(line_nos) > 1:
                    notes.append(f"message streamed over {len(line_nos)} lines; usage counted once")
            else:
                notes.append("no usage block in the transcript")
            first_ts, last_ts = entry["first_ts"], entry["last_ts"]
            start, basis = first_ts, "single record timestamp"
            parent_ts = self.uuid_ts.get(entry["parent"]) if isinstance(entry["parent"], str) else None
            if parent_ts is not None and first_ts is not None and parent_ts <= first_ts:
                start, basis = parent_ts, "parent record to last streamed block"
            u = chosen or {}
            details = u.get("output_tokens_details")
            reasoning = count(details.get("thinking_tokens")) if isinstance(details, dict) else None
            prov = Provenance(entry["file"], line_nos)
            out.append(ModelCall(
                call_id=entry["mid"], model=entry["model"], start_ns=start, end_ns=last_ts,
                timing_basis=basis, input_tokens=count(u.get("input_tokens")),
                cache_read_tokens=count(u.get("cache_read_input_tokens")),
                cache_creation_tokens=count(u.get("cache_creation_input_tokens")),
                output_tokens=count(u.get("output_tokens")), reasoning_tokens=reasoning,
                accounting=INPUT_EXCLUDES_CACHE, provenance=prov, sidechain=entry["sidechain"],
                agent_id=entry["agent"], notes=tuple(notes)))
            iterations = u.get("iterations")
            if isinstance(iterations, list):
                n = 0
                for it in iterations:
                    if isinstance(it, dict) and it.get("type") == "advisor_message":
                        n += 1
                        out.append(ModelCall(
                            call_id=f"{entry['mid']}#advisor{n}", model=clean_label(it.get("model"), 80),
                            start_ns=last_ts, end_ns=last_ts, timing_basis="single record timestamp",
                            input_tokens=count(it.get("input_tokens")),
                            cache_read_tokens=count(it.get("cache_read_input_tokens")),
                            cache_creation_tokens=count(it.get("cache_creation_input_tokens")),
                            output_tokens=count(it.get("output_tokens")), reasoning_tokens=None,
                            accounting=INPUT_EXCLUDES_CACHE, provenance=prov, kind="advisor",
                            sidechain=entry["sidechain"], agent_id=entry["agent"],
                            notes=("billed inside another message; not part of that message's own usage",)))
        return out

    def tool_calls(self):
        out = []
        for entry in self.tools.values():
            result = self.results.get(entry["id"])
            notes = []
            end, flag, lines = entry["ts"], None, (entry["line"],)
            if result is None:
                notes.append("no tool result recorded (interrupted or still running)")
            else:
                r_ts, flag, r_line = result
                lines = (entry["line"], r_line)
                if r_ts is not None and entry["ts"] is not None and r_ts >= entry["ts"]:
                    end = r_ts
                if flag is None:
                    notes.append("tool result has no is_error field")
            out.append(ToolCall(tool_id=entry["id"], name=entry["name"], start_ns=entry["ts"], end_ns=end,
                                is_error=flag, provenance=Provenance(entry["file"], lines),
                                sidechain=entry["sidechain"], agent_id=entry["agent"], notes=tuple(notes)))
        return out


def read_session(path, include_subagents: bool = True) -> RunRecord:
    """Read one Claude Code session transcript, plus its sub-agent files, into a RunRecord."""
    path = Path(path)
    records, digest, bad = read_jsonl(path)
    version = looks_like_session(records)
    if version is None:
        raise TraceFormatError("Not a Claude Code session transcript (no session records found).")
    builder = _Builder(path.name)
    builder.add_file(records, path.name, False, None)
    hashes = [digest]
    unreadable = bad
    sub_files = 0
    session_dir = path.with_suffix("")
    sub_root = session_dir / "subagents"
    if include_subagents and sub_root.is_dir():
        for sub in sorted(sub_root.rglob("*.jsonl")):
            sub_records, sub_digest, sub_bad = read_jsonl(sub)
            if not sub_records:
                continue
            sub_files += 1
            hashes.append(sub_digest)
            unreadable += sub_bad
            label = "subagents/" + sub.relative_to(sub_root).as_posix()
            builder.add_file(sub_records, label, True, clean_label(sub.stem, 40))
    if builder.records_seen == 0:
        raise TraceFormatError(
            f"Detected {FORMAT} (version field seen: {version or 'none'}) but it holds no user or assistant records.")
    run = RunRecord(format=FORMAT, format_version=", ".join(builder.versions[:3]) or None,
                    session_id=builder.session_id, source_file=path.name, provider="anthropic",
                    source_sha256=tuple(hashes), sub_agent_files=sub_files, excluded=dict(builder.excluded))
    run.model_calls = builder.model_calls()
    run.tool_calls = builder.tool_calls()
    assign_tool_attempts(run.tool_calls)
    finish_interval(run, builder.stamps)
    run.wall_time_basis = "first to last user or assistant record, sub-agents included"
    if unreadable:
        run.notes.append(f"{unreadable} unreadable line(s) were skipped")
    if len(builder.versions) > 1:
        run.notes.append("records carry more than one version field (resumed or upgraded session)")
    if run.sub_agent_files == 0 and any(c.sidechain for c in run.model_calls):
        run.notes.append("sidechain records were read from the session file itself")
    return run
