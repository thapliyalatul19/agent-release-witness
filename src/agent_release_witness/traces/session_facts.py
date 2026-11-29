# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Per-session facts from a Claude Code transcript that the neutral run record does not carry.

``read_session`` (``claude_code.py``) keeps what every cost check needs: one record per model call with
its token counters. The cost insights need more: the 5-minute and 1-hour cache-creation split, which
calls belong to which conversation thread (the main thread and each sub-agent are separate context
windows), compaction records, what was recorded between two calls, the size of every tool result, the
duration of every long tool call and the size of each block loaded at session start.

This module reads one session file and its ``subagents`` folder line by line, parses only the lines that
carry one of those things, and returns a small :class:`SessionFacts`. It keeps numbers only.

* No prompt, completion, tool argument or tool result text is kept. A tool result contributes its length,
  a shell command contributes one category label (``sleep_or_poll`` or ``other``), a final answer
  contributes its length.
* A model call is counted once per message id, taking the usage of the line with the most output tokens,
  the same rule ``claude_code.py`` uses. Synthetic and API-error messages are left out. Advisor calls
  (billed inside another message) are left out here; the cost tool's own totals still contain them.
* Every record time is passed to ``on_activity`` so a caller can find the spans in which no session
  recorded anything.
"""

from __future__ import annotations

import json
import re
from array import array
from calendar import timegm
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional

from .model import clean_label, count, iso_to_ns

NO_VALUE = -1
MAIN = None  # the thread key of the main conversation

# What was recorded between two model calls of one thread. A cause is only a visible preceding record;
# the transcript does not say that the record broke the cache.
FLAG_COMPACT = 1
FLAG_QUEUED = 2
FLAG_HISTORY_DROPPED = 4
FLAG_LISTING_CHANGE = 8
FLAG_SESSION_CHANGE = 16
FLAG_NAMES = {FLAG_COMPACT: "compaction", FLAG_QUEUED: "queued input",
              FLAG_HISTORY_DROPPED: "history blocks dropped", FLAG_LISTING_CHANGE: "tool or listing change",
              FLAG_SESSION_CHANGE: "credential or session change"}
_ATTACHMENT_FLAGS = {
    "queued_command": FLAG_QUEUED,
    "thinking_drop": FLAG_HISTORY_DROPPED, "thinking_stripped": FLAG_HISTORY_DROPPED,
    "advisor_stripped": FLAG_HISTORY_DROPPED,
    "skill_listing": FLAG_LISTING_CHANGE, "agent_listing_delta": FLAG_LISTING_CHANGE,
    "deferred_tools_delta": FLAG_LISTING_CHANGE, "deferred_tools_record": FLAG_LISTING_CHANGE,
    "mcp_instructions_delta": FLAG_LISTING_CHANGE,
    "credential_org": FLAG_SESSION_CHANGE, "remote_session_change": FLAG_SESSION_CHANGE,
    "command_permissions": FLAG_SESSION_CHANGE,
}

# Blocks the transcript records before the first model call. Bookkeeping snapshots are not blocks.
BLOCK_KINDS = {
    "skill_listing": "skill listing", "agent_listing_delta": "agent listing",
    "instructions": "instruction and memory files", "mcp_instructions_delta": "MCP server instructions",
    "deferred_tools_delta": "deferred tool list", "output_style_instructions": "output style instructions",
}
BOOKKEEPING_ATTACHMENTS = frozenset({"prompt_snapshot"})
BLOCK_TOOL_SCHEMAS = "tool schemas (request shape)"
BLOCK_SYSTEM = "system prompt (request shape)"
BLOCK_HOOK = "start hook output"
BLOCK_OTHER = "other start context"

HARNESS_TRUNCATED = re.compile(r"\A<persisted-output>|\A\s*\[?\.\.\.\s*\d+ (?:lines|chars|characters) (?:truncated|omitted)")
SHELL_TOOLS = frozenset({"Bash", "PowerShell"})
DISPATCH_TOOLS = frozenset({"Agent", "Task"})
CATEGORY_POLL = "sleep_or_poll"
CATEGORY_SHELL = "other_command"
CATEGORY_TOOL = "other_tool"
_POLL = re.compile(r"\bsleep\b|start-sleep|\buntil\b|\bwhile\b|wait-process|timeout\s+/t|\bwatch\b|\bpoll", re.I)
_TS_KEY = b'"timestamp":"'
_ATT_KEY = b'"attachment":{"type":"'
MAX_LINE_PARSE = 40 * 1024 * 1024
_DAY: Dict[bytes, int] = {}


def timestamp_ns(raw: bytes) -> Optional[int]:
    """The last top-level-looking ``"timestamp":"..."`` of a JSON line as Unix nanoseconds, no JSON parse."""
    at = raw.rfind(_TS_KEY)
    if at < 0:
        return None
    start = at + len(_TS_KEY)
    end = raw.find(b'"', start, start + 40)
    if end < 0:
        return None
    text = raw[start:end]
    if len(text) >= 20 and text.endswith(b"Z") and text[10:11] == b"T":
        try:
            base = _DAY.get(text[:10])
            if base is None:
                base = timegm((int(text[0:4]), int(text[5:7]), int(text[8:10]), 0, 0, 0, 0, 0, 0))
                if len(_DAY) < 4096:
                    _DAY[text[:10]] = base
            seconds = base + int(text[11:13]) * 3600 + int(text[14:16]) * 60 + int(text[17:19])
            fraction = text[20:-1] if text[19:20] == b"." else b""
            return seconds * 1_000_000_000 + (int(fraction.ljust(9, b"0")[:9]) if fraction else 0)
        except (ValueError, OverflowError):
            return None
    return iso_to_ns(text.decode("ascii", "replace"))


@dataclass
class ThreadFacts:
    """One conversation thread, calls in time order. ``agent`` is None for the main thread."""

    agent: Optional[str]
    ts: array = field(default_factory=lambda: array("q"))        # first record of the call (ns), NO_VALUE unknown
    ts_end: array = field(default_factory=lambda: array("q"))    # last record of the call (ns)
    plain: array = field(default_factory=lambda: array("q"))
    write: array = field(default_factory=lambda: array("q"))
    read: array = field(default_factory=lambda: array("q"))
    out: array = field(default_factory=lambda: array("q"))
    write_5m: array = field(default_factory=lambda: array("q"))  # NO_VALUE when the split was not recorded
    write_1h: array = field(default_factory=lambda: array("q"))
    flags: array = field(default_factory=lambda: array("H"))     # FLAG_* seen since the previous call
    carried_chars: array = field(default_factory=lambda: array("q"))  # tool-result characters in the cached prefix
    models: List[str] = field(default_factory=list)
    compact_records: int = 0
    summary_records: int = 0
    last_text_chars: Optional[int] = None
    last_result_error: Optional[bool] = None
    last_stop: Optional[str] = None

    @property
    def calls(self) -> int:
        return len(self.ts)

    def context(self, index: int) -> Optional[int]:
        parts = (self.plain[index], self.write[index], self.read[index])
        return None if NO_VALUE in parts else sum(parts)


@dataclass
class ToolStats:
    sizes: array = field(default_factory=lambda: array("q"))  # result length in characters, one per result
    errors: int = 0
    truncated: int = 0
    truncated_chars: int = 0
    results_missing: int = 0  # tool calls with no result in the transcript


@dataclass
class Wait:
    """A tool call whose raw duration reached the wait threshold. Command text is never kept."""

    tool: str
    category: str
    start_ns: int
    end_ns: int


@dataclass
class SessionFacts:
    threads: Dict[Optional[str], ThreadFacts] = field(default_factory=dict)
    tools: Dict[str, ToolStats] = field(default_factory=dict)
    waits: List[Wait] = field(default_factory=list)
    background_shell_calls: int = 0
    dispatch_calls: int = 0
    dispatch_errors: int = 0
    dispatch_async: int = 0
    start_blocks: Dict[str, int] = field(default_factory=dict)
    unreadable_lines: int = 0
    first_ns: Optional[int] = None
    last_ns: Optional[int] = None

    @property
    def main(self) -> Optional[ThreadFacts]:
        return self.threads.get(MAIN)

    def sub_threads(self) -> List[ThreadFacts]:
        return [t for key, t in self.threads.items() if key is not MAIN]


def _shell_category(command) -> str:
    return CATEGORY_POLL if isinstance(command, str) and _POLL.search(command) else CATEGORY_SHELL


def _result_chars(content) -> int:
    if isinstance(content, str):
        return len(content)
    if isinstance(content, list):
        return sum(len(b.get("text", "")) for b in content if isinstance(b, dict) and isinstance(b.get("text"), str))
    return 0


def _result_head(content) -> str:
    if isinstance(content, str):
        return content[:80]
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict) and isinstance(block.get("text"), str):
                return block["text"][:80]
    return ""


def _rendered_chars(record: dict) -> int:
    rendered = record.get("rendered")
    total = 0
    if isinstance(rendered, list):
        for item in rendered:
            content = item.get("content") if isinstance(item, dict) else None
            if isinstance(content, str):
                total += len(content)
    return total


class _Reader:
    def __init__(self, min_wait_ns: int, on_activity: Optional[Callable[[int], None]]):
        self.facts = SessionFacts()
        self.min_wait_ns = min_wait_ns
        self.on_activity = on_activity
        self.calls: Dict[str, dict] = {}
        self.pending_tools: Dict[str, tuple] = {}
        self.pending_flags: Dict[Optional[str], int] = {}
        self.live_chars: Dict[Optional[str], int] = {}
        self.prev_live: Dict[Optional[str], int] = {}
        self.main_started = False
        self.shape_seen = False

    # -- helpers -----------------------------------------------------------------------------------
    def _thread_key(self, record: dict, sidechain_file: bool, agent_default: Optional[str]) -> Optional[str]:
        if sidechain_file:
            return agent_default or "sidechain"
        if record.get("isSidechain"):
            return clean_label(record.get("agentId"), 40) or "sidechain"
        return MAIN

    def _tool(self, name: str) -> ToolStats:
        stats = self.facts.tools.get(name)
        if stats is None:
            stats = self.facts.tools[name] = ToolStats()
        return stats

    # -- one file ----------------------------------------------------------------------------------
    def read_file(self, path: Path, sidechain_file: bool, agent_default: Optional[str], file_label: str) -> None:
        try:
            stream = open(path, "rb")
        except OSError:
            self.facts.unreadable_lines += 1
            return
        spaced = False
        line_no = 0
        with stream:
            for raw in stream:
                line_no += 1
                if line_no == 1:
                    spaced = b'": ' in raw[:300]
                probe = raw.replace(b'": ', b'":').replace(b', "', b',"') if spaced else raw
                if probe.startswith(b'{"type":"api-request'):
                    if probe.startswith(b'{"type":"api-request-shape"') and not sidechain_file and not self.shape_seen:
                        self._shape(raw)
                    continue
                ts = timestamp_ns(probe)
                if ts is not None:
                    if self.on_activity is not None:
                        self.on_activity(ts)
                    if self.facts.first_ns is None or ts < self.facts.first_ns:
                        self.facts.first_ns = ts
                    if self.facts.last_ns is None or ts > self.facts.last_ns:
                        self.facts.last_ns = ts
                self._line(raw, probe, ts, line_no, sidechain_file, agent_default, file_label)

    def _line(self, raw: bytes, probe: bytes, ts: Optional[int], line_no: int, sidechain_file: bool,
              agent_default: Optional[str], file_label: str) -> None:
        if len(raw) > MAX_LINE_PARSE:
            return
        head = probe[:1200]
        att_at = head.find(_ATT_KEY)
        att_type = None
        if att_at >= 0:
            end = head.find(b'"', att_at + len(_ATT_KEY))
            att_type = head[att_at + len(_ATT_KEY):end].decode("ascii", "replace") if end > 0 else None
        want = None
        if att_type is not None:
            want = "attachment"
        elif b'"type":"assistant"' in probe:
            want = "assistant"
        elif b'"tool_result"' in probe:
            want = "result"
        elif b'"isCompactSummary":true' in probe:
            want = "summary"
        elif b'"subtype":"compact_boundary"' in probe:
            want = "boundary"
        if want is None:
            return
        if want == "attachment":
            self._attachment(raw, att_type, sidechain_file, agent_default)
            return
        if want == "summary" or want == "boundary":
            parsed = self._parse(raw)
            if parsed is None:
                return
            key = self._thread_key(parsed, sidechain_file, agent_default)
            thread = self._thread(key)
            if want == "boundary":
                thread.compact_records += 1
            else:
                thread.summary_records += 1
            self.pending_flags[key] = self.pending_flags.get(key, 0) | FLAG_COMPACT
            self.live_chars[key] = 0
            self.prev_live[key] = 0
            return
        record = self._parse(raw)
        if record is None:
            return
        rtype = record.get("type")
        if want == "assistant" and rtype == "assistant":
            self._assistant(record, ts, line_no, sidechain_file, agent_default, file_label)
        elif rtype == "user":
            self._user(record, ts, sidechain_file, agent_default)

    def _parse(self, raw: bytes) -> Optional[dict]:
        try:
            record = json.loads(raw)
        except (ValueError, RecursionError):
            self.facts.unreadable_lines += 1
            return None
        return record if isinstance(record, dict) else None

    def _thread(self, key: Optional[str]) -> ThreadFacts:
        thread = self.facts.threads.get(key)
        if thread is None:
            thread = self.facts.threads[key] = ThreadFacts(agent=key)
        return thread

    # -- records -----------------------------------------------------------------------------------
    def _shape(self, raw: bytes) -> None:
        record = self._parse(raw)
        if record is None:
            return
        shape = record.get("shape")
        if not isinstance(shape, dict):
            return
        self.shape_seen = True
        tools = shape.get("tools")
        if isinstance(tools, list) and tools:
            self.facts.start_blocks[BLOCK_TOOL_SCHEMAS] = sum(len(json.dumps(t, ensure_ascii=False)) for t in tools)
        system = shape.get("system")
        if system:
            self.facts.start_blocks[BLOCK_SYSTEM] = len(json.dumps(system, ensure_ascii=False))

    def _attachment(self, raw: bytes, att_type: Optional[str], sidechain_file: bool,
                    agent_default: Optional[str]) -> None:
        flag = _ATTACHMENT_FLAGS.get(att_type or "")
        key = agent_default if sidechain_file else MAIN
        if flag:
            self.pending_flags[key] = self.pending_flags.get(key, 0) | flag
        if sidechain_file or self.main_started or att_type in BOOKKEEPING_ATTACHMENTS or not att_type:
            return
        record = self._parse(raw)
        if record is None or record.get("isSidechain"):
            return
        size = _rendered_chars(record)
        if size <= 0:
            return
        if att_type in BLOCK_KINDS:
            kind = BLOCK_KINDS[att_type]
        elif att_type.startswith("hook"):
            kind = BLOCK_HOOK
        else:
            kind = BLOCK_OTHER
        self.facts.start_blocks[kind] = self.facts.start_blocks.get(kind, 0) + size

    def _assistant(self, record: dict, ts: Optional[int], line_no: int, sidechain_file: bool,
                   agent_default: Optional[str], file_label: str) -> None:
        message = record.get("message")
        if not isinstance(message, dict):
            return
        if message.get("model") == "<synthetic>" or record.get("isApiErrorMessage"):
            return
        key = self._thread_key(record, sidechain_file, agent_default)
        mid = message.get("id")
        if not isinstance(mid, str) or not mid:
            request_id = record.get("requestId")
            mid = f"request:{request_id}" if isinstance(request_id, str) and request_id else f"{file_label}:{line_no}"
        entry = self.calls.get(mid)
        if entry is None:
            entry = self.calls[mid] = {"key": key, "first": ts, "last": ts, "model": None, "best": None, "stop": None,
                                       "flags": self.pending_flags.pop(key, 0), "order": len(self.calls),
                                       "carried": self.prev_live.get(key, 0)}
            self.prev_live[key] = self.live_chars.get(key, 0)
            if key is MAIN:
                self.main_started = True
            self._thread(key)
        if ts is not None:
            entry["first"] = ts if entry["first"] is None else min(entry["first"], ts)
            entry["last"] = ts if entry["last"] is None else max(entry["last"], ts)
        if entry["model"] is None:
            entry["model"] = clean_label(message.get("model"), 80)
        if message.get("stop_reason"):
            entry["stop"] = str(message["stop_reason"])[:30]
        usage = message.get("usage")
        if isinstance(usage, dict):
            out = count(usage.get("output_tokens"))
            if entry["best"] is None or (out or 0) >= entry["best"][0]:
                split = usage.get("cache_creation")
                w5 = w1 = None
                if isinstance(split, dict):
                    w5, w1 = count(split.get("ephemeral_5m_input_tokens")), count(split.get("ephemeral_1h_input_tokens"))
                entry["best"] = (out or 0, count(usage.get("input_tokens")), count(usage.get("cache_creation_input_tokens")),
                                 count(usage.get("cache_read_input_tokens")), out, w5, w1)
        content = message.get("content")
        if not isinstance(content, list):
            return
        thread = self._thread(key)
        for block in content:
            if not isinstance(block, dict):
                continue
            kind = block.get("type")
            if kind == "tool_use":
                self._tool_use(block, ts, key)
            elif kind == "text":
                text = block.get("text")
                if isinstance(text, str) and text.strip():
                    thread.last_text_chars = len(text)

    def _tool_use(self, block: dict, ts: Optional[int], key: Optional[str]) -> None:
        tool_id = block.get("id")
        if not isinstance(tool_id, str) or not tool_id or tool_id in self.pending_tools:
            return
        name = clean_label(block.get("name"), 120) or "(unnamed)"
        inp = block.get("input") if isinstance(block.get("input"), dict) else {}
        background = bool(inp.get("run_in_background"))
        category = CATEGORY_TOOL
        if name in SHELL_TOOLS:
            category = _shell_category(inp.get("command"))
            if background:
                self.facts.background_shell_calls += 1
        if name in DISPATCH_TOOLS:
            self.facts.dispatch_calls += 1
        self.pending_tools[tool_id] = (name, ts, key, background, category)

    def _user(self, record: dict, ts: Optional[int], sidechain_file: bool, agent_default: Optional[str]) -> None:
        message = record.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, list):
            return
        key = self._thread_key(record, sidechain_file, agent_default)
        thread = self._thread(key)
        for block in content:
            if not isinstance(block, dict) or block.get("type") != "tool_result":
                continue
            tool_id = block.get("tool_use_id")
            use = self.pending_tools.pop(tool_id, None) if isinstance(tool_id, str) else None
            name = use[0] if use else "(unmatched result)"
            stats = self._tool(name)
            body = block.get("content")
            chars = _result_chars(body)
            stats.sizes.append(chars)
            flag = block.get("is_error")
            is_error = flag if isinstance(flag, bool) else None
            if is_error:
                stats.errors += 1
            thread.last_result_error = is_error
            if HARNESS_TRUNCATED.search(_result_head(body)):
                stats.truncated += 1
                stats.truncated_chars += chars
            self.live_chars[key] = self.live_chars.get(key, 0) + chars
            if use is None:
                continue
            _, start, _, background, category = use
            if name in DISPATCH_TOOLS:
                if is_error:
                    self.facts.dispatch_errors += 1
                result = record.get("toolUseResult")
                if isinstance(result, dict) and (result.get("isAsync") is True or result.get("status") == "async_launched"):
                    self.facts.dispatch_async += 1
                continue  # the run of a dispatched agent is its own thread
            if background or start is None or ts is None or ts < start:
                continue
            if ts - start >= self.min_wait_ns:
                self.facts.waits.append(Wait(name, category, start, ts))

    # -- finish ------------------------------------------------------------------------------------
    def finish(self) -> SessionFacts:
        for _, use in self.pending_tools.items():
            self._tool(use[0]).results_missing += 1
        by_thread: Dict[Optional[str], List[dict]] = {}
        for entry in self.calls.values():
            by_thread.setdefault(entry["key"], []).append(entry)
        for key, entries in by_thread.items():
            thread = self._thread(key)
            entries.sort(key=lambda e: (e["first"] is None, e["first"] or 0, e["order"]))
            for e in entries:
                best = e["best"]
                _, plain, write, read, out, w5, w1 = best if best else (0, None, None, None, None, None, None)
                thread.ts.append(NO_VALUE if e["first"] is None else e["first"])
                thread.ts_end.append(NO_VALUE if e["last"] is None else e["last"])
                for target, value in ((thread.plain, plain), (thread.write, write), (thread.read, read), (thread.out, out),
                                      (thread.write_5m, w5), (thread.write_1h, w1)):
                    target.append(NO_VALUE if value is None else value)
                thread.flags.append(e["flags"])
                thread.carried_chars.append(e["carried"])
                thread.models.append(e["model"] or "unknown")
            if entries:
                thread.last_stop = entries[-1]["stop"]
        return self.facts


def extract_session_facts(path, *, include_subagents: bool = True, min_wait_s: float = 300.0,
                          on_activity: Optional[Callable[[int], None]] = None) -> SessionFacts:
    """Read one Claude Code session file and its ``<session>/subagents/*.jsonl`` files into facts."""
    path = Path(path)
    reader = _Reader(int(min_wait_s * 1_000_000_000), on_activity)
    reader.read_file(path, False, None, path.name)
    sub_root = path.with_suffix("") / "subagents"
    if include_subagents and sub_root.is_dir():
        for sub in sorted(sub_root.rglob("*.jsonl")):
            reader.read_file(sub, True, clean_label(sub.stem, 40), "subagents/" + sub.relative_to(sub_root).as_posix())
    return reader.finish()


def session_files(path) -> List[Path]:
    """The session file and its sub-agent files, for a caller that only needs their record times."""
    path = Path(path)
    out = [path]
    sub_root = path.with_suffix("") / "subagents"
    if sub_root.is_dir():
        out.extend(sorted(sub_root.rglob("*.jsonl")))
    return out


def scan_activity(path, on_activity: Callable[[int], None]) -> None:
    """Pass the record time of every line of one file to ``on_activity``. No JSON is parsed."""
    try:
        with open(path, "rb") as stream:
            for raw in stream:
                if raw.startswith(b'{"type":"api-request'):
                    continue
                ts = timestamp_ns(raw)
                if ts is not None:
                    on_activity(ts)
    except OSError:
        return
