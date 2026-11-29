# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""A streaming read of what a run SAID at its end and what it DID, for the claim check.

``session_scan`` summarises tool calls for surveys and drops their inputs. The claim check needs the
opposite: the final answer, the shell commands and file writes the run made, and a short head and
tail of each result. This module reads one transcript file line by line, keeps one small summary
(:class:`RunScan`) and lets the file go.

Two formats are read.

Claude Code session files (``<project>/<session>.jsonl``, sub-agent files below ``<session>/subagents``):

* the final answer is the text of the last assistant message that is not an API error. Claude Code
  writes one record per content block, so the text blocks of one message are joined. A transcript that
  ends on a tool call has no final answer (``ended_on_tool``).
* shell commands are ``Bash`` and ``PowerShell`` tool calls. Their result carries an error flag; the
  text of a failed result starts with ``Exit code N``. Success means exit code 0.
* file writes are ``Write``, ``Edit``, ``MultiEdit`` and ``NotebookEdit`` calls with their error flag.

Codex rollouts (``rollout-*.jsonl``):

* the final answer is the last ``task_complete`` message, or the last ``AgentMessage`` with phase
  ``final_answer``.
* shell commands are ``CommandExecution`` items, which carry the command, the exit code and the
  combined output. File writes are ``FileChange`` items with a status.

What Codex lacks, compared with Claude Code: no separate error flag (only the exit code), stdout and
stderr merged into one string, no sub-agent files, and the command is usually wrapped in a shell
invocation that this module unwraps. A command run inside a script that the model wrote is one step.

Nothing is kept except short heads and tails of results and the command text itself, cut to a few
thousand characters. Reports built on this never print any of it by default.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Set, Tuple

from .error_classes import CLASSES, HARNESS, HOOK_BLOCK, INTERRUPT, PERMISSION, classify
from .model import clean_label, iso_to_ns
from .session_scan import iter_session_paths, project_and_parent

CMD_KEEP = 6000
HEAD_KEEP = 400
TAIL_KEEP = 3000
FINAL_KEEP = 24000
MAX_LINE_PARSE = 40 * 1024 * 1024

SHELL_TOOLS = ("Bash", "PowerShell")
WRITE_TOOLS = ("Write", "Edit", "MultiEdit", "NotebookEdit")
AGENT_TOOLS = ("Agent", "Task")
_NOT_RUN = {HOOK_BLOCK, PERMISSION, HARNESS, INTERRUPT}

_TS = re.compile(rb'"timestamp":"(\d{4}-\d\d-\d\dT[0-9:.]+Z?)"')
_EXIT = re.compile(r"^Exit code (-?\d+)")


@dataclass
class Step:
    """One shell command or one file write the run made."""

    kind: str  # "shell" or "write"
    line: int
    tool: str
    text: str  # the command text, or the file path of a write
    ts_ns: Optional[int] = None
    result_line: Optional[int] = None
    has_result: bool = False
    ran: bool = True  # False when the harness refused the call (hook, permission, interrupt)
    is_error: Optional[bool] = None
    exit_code: Optional[int] = None
    background: bool = False
    head: str = ""
    tail: str = ""
    op: str = ""  # a write's operation (add, update, delete) when the format says
    source: str = ""  # the file label this step came from; set when steps of several files are merged


@dataclass
class RunScan:
    path: str
    label: str
    project: str
    agent: str  # "claude" or "codex"
    is_subagent: bool
    session_id: Optional[str] = None
    parent_session_id: Optional[str] = None
    first_ns: Optional[int] = None
    final_text: Optional[str] = None
    final_line: Optional[int] = None
    final_ns: Optional[int] = None
    ended_on_tool: bool = False
    steps: List[Step] = field(default_factory=list)
    delegated: int = 0  # sub-agent dispatches made by this run
    unreadable_lines: int = 0
    last_activity: int = 0  # Codex: the line of the last command or file change
    is_session: bool = True
    outside_window: bool = False
    notes: List[str] = field(default_factory=list)


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            piece = block.get("text") if isinstance(block, dict) else None
            if isinstance(piece, str):
                parts.append(piece)
        return "\n".join(parts)
    return ""


def _in_window(ns: Optional[int], since_ns: Optional[int], until_ns: Optional[int]) -> bool:
    if ns is None:
        return since_ns is None and until_ns is None
    return (since_ns is None or ns >= since_ns) and (until_ns is None or ns < until_ns)


def sniff_agent(path: Path) -> str:
    """``"codex"`` for a rollout (a ``session_meta`` record first), otherwise ``"claude"``."""
    try:
        with open(path, "rb") as stream:
            head = stream.read(4000)
    except OSError:
        return "claude"
    if b'"type":"session_meta"' in head[:200] or b'"type": "session_meta"' in head[:200]:
        return "codex"
    return "claude"


def _fill_result(step: Step, content, flag, line_no: int, ts: Optional[int]) -> None:
    text = _text_of(content)
    step.has_result = True
    step.result_line = line_no
    step.is_error = flag if isinstance(flag, bool) else False
    m = _EXIT.match(text)
    if m:
        step.exit_code = int(m.group(1))
    elif step.is_error:
        step.exit_code = None
        if classify(text[:2000], None, None).error_class in _NOT_RUN:
            step.ran = False
    else:
        step.exit_code = 0
    if text.startswith("Command running in background"):
        step.background = True
        step.exit_code = None
    step.head = text[:HEAD_KEEP]
    step.tail = text[-TAIL_KEEP:] if len(text) > HEAD_KEEP else ""


def scan_claude_file(path, with_steps: bool = True) -> RunScan:
    path = Path(path)
    project, parent, is_sub, _ = project_and_parent(path)
    scan = RunScan(path=str(path), label=("subagents/" if is_sub else "") + path.name, project=project, agent="claude",
                   is_subagent=is_sub, parent_session_id=parent)
    steps: Dict[str, Step] = {}
    final: Optional[dict] = None  # {"mid", "texts", "line", "ts"}
    try:
        stream = open(path, "rb")
    except OSError:
        scan.notes.append("the file could not be opened")
        scan.is_session = False
        return scan
    line_no = 0
    with stream:
        spaced = False
        for raw in stream:
            line_no += 1
            if line_no == 1:
                spaced = b'": ' in raw[:300]
            probe = raw.replace(b'": ', b'":').replace(b', "', b',"') if spaced else raw
            if scan.first_ns is None:
                tm = _TS.search(probe[:6000])
                if tm:
                    scan.first_ns = iso_to_ns(tm.group(1).decode("ascii"))
            is_assistant_text = b'"type":"text"' in probe and b'"role":"assistant"' in probe
            has_use = b'"tool_use"' in probe
            has_result = b'"tool_result"' in probe
            if not (is_assistant_text or has_use or has_result):
                if scan.session_id is None and probe.startswith(b'{"') and b'"sessionId":"' in probe[:1500]:
                    m = re.search(rb'"sessionId":"([\w\-]{4,80})"', probe[:1500])
                    if m:
                        scan.session_id = m.group(1).decode("ascii")
                continue
            if len(raw) > MAX_LINE_PARSE:
                continue
            try:
                rec = json.loads(raw)
            except (ValueError, RecursionError):
                scan.unreadable_lines += 1
                continue
            if not isinstance(rec, dict):
                continue
            if scan.session_id is None and isinstance(rec.get("sessionId"), str):
                scan.session_id = clean_label(rec["sessionId"], 80)
            rtype = rec.get("type")
            ts = iso_to_ns(rec.get("timestamp"))
            message = rec.get("message") if isinstance(rec.get("message"), dict) else {}
            content = message.get("content")
            if rtype == "assistant" and isinstance(content, list):
                side = rec.get("isSidechain") is True and not is_sub
                synthetic = message.get("model") == "<synthetic>" or rec.get("isApiErrorMessage") is True
                mid = message.get("id") if isinstance(message.get("id"), str) else None
                for block in content:
                    if not isinstance(block, dict):
                        continue
                    btype = block.get("type")
                    if btype == "text" and not synthetic and not side:
                        text = block.get("text")
                        if isinstance(text, str) and text.strip():
                            if final is not None and mid is not None and final["mid"] == mid:
                                final["texts"].append(text)
                            else:
                                final = {"mid": mid, "texts": [text], "line": line_no, "ts": ts}
                    elif btype == "tool_use":
                        if not side:
                            final = None  # a later tool call means the last text was not the end of the run
                        name = block.get("name")
                        tid = block.get("id")
                        inp = block.get("input") if isinstance(block.get("input"), dict) else {}
                        if name in AGENT_TOOLS:
                            scan.delegated += 1
                        elif with_steps and isinstance(tid, str) and tid not in steps:
                            if name in SHELL_TOOLS:
                                cmd = inp.get("command") if isinstance(inp.get("command"), str) else ""
                                st = Step("shell", line_no, name, cmd[:CMD_KEEP], ts_ns=ts)
                                st.background = inp.get("run_in_background") is True
                                steps[tid] = st
                                scan.steps.append(st)
                            elif name in WRITE_TOOLS:
                                p = inp.get("file_path") or inp.get("notebook_path")
                                if isinstance(p, str) and p:
                                    st = Step("write", line_no, name, p[:1000], ts_ns=ts)
                                    steps[tid] = st
                                    scan.steps.append(st)
            elif rtype == "user" and isinstance(content, list) and has_result and steps:
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "tool_result":
                        st = steps.get(block.get("tool_use_id"))
                        if st is not None and not st.has_result:
                            _fill_result(st, block.get("content"), block.get("is_error"), line_no, ts)
    if final is not None:
        text = "\n".join(final["texts"])
        scan.final_text = text[:FINAL_KEEP]
        scan.final_line, scan.final_ns = final["line"], final["ts"]
    elif scan.steps or scan.delegated:
        scan.ended_on_tool = True
    if scan.session_id is None and not scan.steps and final is None and scan.first_ns is None:
        scan.is_session = False
    return scan


def _codex_command_text(command) -> str:
    """The command a Codex item records: a list such as ``[shell, "-Command", script]`` becomes the script."""
    if isinstance(command, list):
        parts = [str(x) for x in command]
        for i, part in enumerate(parts[1:], 1):
            if part.lower() in ("-command", "-c", "-lc", "/c", "-noprofile", "-encodedcommand") and i + 1 < len(parts):
                if part.lower() == "-noprofile":
                    continue
                return " ".join(parts[i + 1:])
        return " ".join(parts)
    return str(command or "")


def scan_codex_file(path, with_steps: bool = True) -> RunScan:
    path = Path(path)
    scan = RunScan(path=str(path), label=path.name, project=_codex_project(path), agent="codex", is_subagent=False)
    final: Optional[Tuple[str, int, Optional[int]]] = None
    try:
        stream = open(path, "rb")
    except OSError:
        scan.notes.append("the file could not be opened")
        scan.is_session = False
        return scan
    line_no = 0
    with stream:
        for raw in stream:
            line_no += 1
            if scan.first_ns is None:
                tm = _TS.search(raw[:2000])
                if tm:
                    scan.first_ns = iso_to_ns(tm.group(1).decode("ascii"))
            wanted = (b'"CommandExecution"' in raw or b'"FileChange"' in raw or b'"AgentMessage"' in raw
                      or b'"task_complete"' in raw or (scan.session_id is None and b'"session_meta"' in raw[:200]))
            if not wanted or len(raw) > MAX_LINE_PARSE:
                continue
            try:
                rec = json.loads(raw)
            except (ValueError, RecursionError):
                scan.unreadable_lines += 1
                continue
            if not isinstance(rec, dict):
                continue
            payload = rec.get("payload") if isinstance(rec.get("payload"), dict) else {}
            rtype, ptype = rec.get("type"), payload.get("type")
            ts = iso_to_ns(rec.get("timestamp"))
            if rtype == "session_meta" and scan.session_id is None:
                scan.session_id = clean_label(payload.get("id") or payload.get("session_id"), 64)
            elif rtype == "event_msg" and ptype == "task_complete":
                msg = payload.get("last_agent_message")
                if isinstance(msg, str) and msg.strip():
                    final = (msg, line_no, ts)
            elif rtype == "event_msg" and ptype == "item_completed":
                item = payload.get("item") if isinstance(payload.get("item"), dict) else {}
                itype = item.get("type")
                if itype == "AgentMessage":
                    text = _text_of(item.get("content"))
                    if text.strip() and item.get("phase") in ("final_answer", "final"):
                        final = (text, line_no, ts)
                elif itype == "CommandExecution" and with_steps:
                    status = item.get("status")
                    code = item.get("exit_code")
                    out = item.get("aggregated_output") if isinstance(item.get("aggregated_output"), str) else ""
                    st = Step("shell", line_no, "CommandExecution", _codex_command_text(item.get("command"))[:CMD_KEEP], ts_ns=ts,
                              result_line=line_no, has_result=True)
                    st.ran = status in ("completed", "failed")
                    st.exit_code = code if isinstance(code, int) and not isinstance(code, bool) else None
                    st.is_error = (st.exit_code != 0) if st.exit_code is not None else (status == "failed" or None)
                    st.head = out[:HEAD_KEEP]
                    st.tail = out[-TAIL_KEEP:] if len(out) > HEAD_KEEP else ""
                    scan.steps.append(st)
                    scan.last_activity = line_no
                elif itype == "FileChange" and with_steps:
                    status = item.get("status")
                    changes = item.get("changes") if isinstance(item.get("changes"), dict) else {}
                    for p, info in list(changes.items())[:200]:
                        op = info.get("type") if isinstance(info, dict) else ""
                        st = Step("write", line_no, "FileChange", str(p)[:1000], ts_ns=ts, result_line=line_no, has_result=True,
                                  op=str(op or ""))
                        st.ran = status in ("completed", "failed")
                        st.is_error = status != "completed"
                        scan.steps.append(st)
                    scan.last_activity = line_no
    if final is not None:
        if scan.last_activity > final[1]:
            scan.ended_on_tool = True  # work happened after the last completed answer
        else:
            scan.final_text = final[0][:FINAL_KEEP]
            scan.final_line, scan.final_ns = final[1], final[2]
    elif scan.steps:
        scan.ended_on_tool = True
    return scan


def _codex_project(path: Path) -> str:
    return "codex"


def scan_run_file(path, with_steps: bool = True) -> RunScan:
    """Scan one transcript file of either format."""
    return scan_codex_file(path, with_steps) if sniff_agent(Path(path)) == "codex" else scan_claude_file(path, with_steps)


def run_groups(inputs, include_subagents: bool = True, since_ns: Optional[int] = None) -> Iterator[List[Path]]:
    """Transcript files grouped by run: a main session file first, then its sub-agent files.

    A sub-agent file whose parent session is not among the inputs is a group of its own. A file last written
    before ``since_ns`` is skipped without being opened; its sub-agent files are still found by name,
    because a main session that started before the window can have sub-agents the window selects.
    """
    mains: Dict[str, List[Path]] = {}
    orphans: List[Path] = []
    order: List[str] = []
    paths = list(iter_session_paths(inputs, include_subagents=include_subagents, since_ns=since_ns))
    index: Dict[str, str] = {}
    for p in paths:
        _, parent, is_sub, _ = project_and_parent(p)
        if not is_sub:
            key = os.path.normcase(os.path.abspath(p))
            mains.setdefault(key, [p])
            order.append(key)
            index[os.path.normcase(os.path.abspath(p.with_suffix("")))] = key
    for p in paths:
        _, parent, is_sub, _ = project_and_parent(p)
        if not is_sub:
            continue
        parts = p.parts
        i = len(parts) - 2 - list(reversed(parts[:-1])).index("subagents")
        session_dir = os.path.normcase(os.path.abspath(Path(*parts[:i])))
        key = index.get(session_dir)
        if key is not None:
            mains[key].append(p)
        else:
            orphans.append(p)
    for key in order:
        yield mains[key]
    for p in orphans:
        yield [p]


__all__ = ["RunScan", "Step", "run_groups", "scan_claude_file", "scan_codex_file", "scan_run_file", "sniff_agent",
           "CLASSES"]
