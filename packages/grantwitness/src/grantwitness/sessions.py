# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Tools held and never used, straight from Claude Code session transcripts.

A transcript records the tools the agent was offered (the request's tool list, the
``deferred_tools_record`` / ``deferred_tools_delta`` attachments) and every ``tool_use``
call. This module judges each SESSION on its own: a tool is "held and unused" for the
sessions that actually held it. It never builds one union catalog and calls everything in it
unused, because a headless worker that held 15 tools must not be charged with the 250 a
different session held.

Sessions and sub-agents: a sub-agent file (``<session>/subagents/*.jsonl``) is attributed to
its parent session by the folder name. The session holds the union of the tools its files were
offered and made the union of their calls.

The same per-session judgement is applied to skills and agent types (see ``listings.py``): the skill listing
and the agent-type listing offered at start against the ``Skill`` calls, slash commands and ``Agent`` dispatches.

Only tool names, server names, skill names and agent type names are read. Argument values and prompt text never
leave the scanner.
"""

from __future__ import annotations

import statistics
from collections import Counter, defaultdict
from typing import Dict, List, Optional, Set, Tuple

from agent_release_witness.traces.sections import Document, Section, Table
from agent_release_witness.traces.session_scan import (iter_session_paths, project_and_parent, project_matches,
                                                       scan_session_file, window_bounds)

from .listings import (DEFAULT_REFUSED_MIN, DEFAULT_REFUSED_RATE, DEFAULT_SUBSTANTIVE_CALLS, ListingState, agent_sections,
                       roll_up, skill_sections)

SCHEMA_VERSION = "1.0"
BUILTIN = "(built-in and other non-MCP tools)"
CHARS_PER_TOKEN = 4


def split_tool(name: str) -> Tuple[str, str]:
    """``mcp__server__tool`` to ``(server, tool)``. Anything else is a built-in: ``(BUILTIN, name)``."""
    if name.startswith("mcp__"):
        parts = name.split("__", 2)
        if len(parts) == 3 and parts[1]:
            return parts[1], parts[2]
    return BUILTIN, name


class _Unit:
    """Everything one session (its main file plus sub-agent files) was offered and did."""

    __slots__ = ("offered", "called", "calls", "entrypoint", "files", "lists", "first_ns", "listing")

    def __init__(self):
        self.offered: Dict[str, int] = {}  # tool name -> context chars when known, else -1
        self.called: Counter = Counter()
        self.entrypoint: Optional[str] = None
        self.files = 0
        self.lists = 0  # files that carried a tool list
        self.first_ns: Optional[int] = None
        self.listing = ListingState()  # skills and agent types offered and used


def _cost_chars(tool) -> int:
    """Chars this tool costs in context: its schema when it is loaded eagerly, else its listing line."""
    if tool.eager and tool.schema_chars is not None:
        return tool.schema_chars
    if tool.listing_chars is not None:
        return tool.listing_chars
    if tool.schema_chars is not None and not tool.eager:
        return -1  # a schema is known but only costs context if the tool is loaded; the listing line is not
    return -1


def _tokens(chars: float) -> int:
    return int(round(chars / CHARS_PER_TOKEN))


def _pct(part, whole, digits=0):
    return "-" if not whole else f"{100.0 * part / whole:.{digits}f}%"


def build_session_audit(inputs, since: Optional[str] = None, until: Optional[str] = None, projects=(),
                        exclude_projects=(), include_subagents: bool = True, top_tools: int = 8, exempt_skills=(),
                        refused_rate: float = DEFAULT_REFUSED_RATE, refused_min: int = DEFAULT_REFUSED_MIN,
                        substantive_calls: int = DEFAULT_SUBSTANTIVE_CALLS) -> dict:
    """Audit the tools, skills and agent types held and used across Claude Code sessions. Returns a JSON-safe dict."""
    since_ns, until_ns = window_bounds(since, until)
    units: Dict[str, _Unit] = {}
    files = {"read": 0, "main": 0, "subagent": 0, "skipped_by_project": 0, "not_a_session": 0, "tool_list_missing": 0}
    seen_ids: Set[str] = set()
    for path in iter_session_paths(inputs, include_subagents=include_subagents, since_ns=since_ns):
        project, _, is_sub, _ = project_and_parent(path)
        if not project_matches(project, projects, exclude_projects):
            files["skipped_by_project"] += 1
            continue
        scan = scan_session_file(path, since_ns, until_ns, seen_ids, collect_listings=True)
        if not scan.is_session or (scan.first_ns is None and not scan.calls):
            files["not_a_session"] += 1
            continue
        if scan.outside_window:
            continue
        files["read"] += 1
        files["subagent" if is_sub else "main"] += 1
        unit = units.setdefault(scan.unit_session, _Unit())
        unit.files += 1
        unit.listing.absorb(scan)
        if scan.entrypoint and (unit.entrypoint is None or not is_sub):
            unit.entrypoint = scan.entrypoint
        if scan.offered_known:
            unit.lists += 1
            for name, tool in scan.offered.items():
                cost = _cost_chars(tool)
                if unit.offered.get(name, -1) < cost or name not in unit.offered:
                    unit.offered[name] = cost
        else:
            files["tool_list_missing"] += 1
        for call in scan.calls:
            if call.name:
                unit.called[call.name] += 1
    result = _roll_up(units, files, since, until, projects, exclude_projects, include_subagents, top_tools)
    result.update(roll_up({k: u.listing for k, u in units.items()}, {k: u.entrypoint for k, u in units.items()},
                          exempt=exempt_skills, refused_rate=refused_rate, refused_min=refused_min,
                          substantive_calls=substantive_calls))
    return result


def _roll_up(units, files, since, until, projects, exclude_projects, include_subagents, top_tools) -> dict:
    with_list = {k: u for k, u in units.items() if u.lists}
    no_list = len(units) - len(with_list)
    # per tool: sessions holding, sessions calling, total calls
    holding: Counter = Counter()
    calling: Counter = Counter()
    call_total: Counter = Counter()
    cost_by_tool: Dict[str, List[int]] = defaultdict(list)
    per_session_stats = defaultdict(lambda: {"sessions": 0, "held": [], "unused": [], "mcp_held": [], "mcp_unused": []})
    unused_cost_known_chars: List[int] = []
    unused_per_session: List[int] = []
    unused_cost_unknown = 0
    called_names_all: Set[str] = set()
    for u in units.values():
        for name, n in u.called.items():
            calling[name] += 1
            call_total[name] += n
            called_names_all.add(name)
    mcp_none = Counter()
    mcp_sessions = Counter()
    by_entry: Dict[str, dict] = defaultdict(lambda: {"sessions": 0, "no_mcp_call": 0, "with_list": 0, "held": [], "unused": [],
                                                     "holding_mcp": 0, "held_mcp_none_called": 0})
    holding_mcp_sessions = held_mcp_none_called = 0
    for key, u in units.items():
        entry = u.entrypoint or "(entrypoint not recorded)"
        row = by_entry[entry]
        row["sessions"] += 1
        called_mcp = any(n.startswith("mcp__") for n in u.called)
        row["no_mcp_call"] += 0 if called_mcp else 1
        if not u.lists:
            continue
        row["with_list"] += 1
        held = list(u.offered)
        unused = [n for n in held if n not in u.called]
        row["held"].append(len(held))
        row["unused"].append(len(unused))
        if any(n.startswith("mcp__") for n in held):
            row["holding_mcp"] += 1
            holding_mcp_sessions += 1
            if not any(n.startswith("mcp__") and n in u.offered for n in u.called):
                row["held_mcp_none_called"] += 1
                held_mcp_none_called += 1
        for name in held:
            holding[name] += 1
            if u.offered[name] >= 0:
                cost_by_tool[name].append(u.offered[name])
        unused_per_session.append(sum(u.offered[n] for n in unused if u.offered[n] >= 0))
        for name in unused:
            c = u.offered[name]
            if c >= 0:
                unused_cost_known_chars.append(c)
            else:
                unused_cost_unknown += 1
    # per server
    servers: Dict[str, dict] = {}
    every_name = set(holding) | called_names_all
    for name in every_name:
        server, tool = split_tool(name)
        s = servers.setdefault(server, {"server": server, "tools_offered": set(), "tools_used": set(), "sessions_holding": 0,
                                        "sessions_calling": 0, "calls": 0, "tools": {}, "_hold": set(), "_call": set()})
        if holding[name]:
            s["tools_offered"].add(tool)
        if call_total[name]:
            s["tools_used"].add(tool)
            s["calls"] += call_total[name]
        s["tools"][tool] = {"tool": tool, "sessions_holding": holding[name], "sessions_calling": calling[name],
                            "calls": call_total[name]}
    server_hold: Counter = Counter()
    server_call: Counter = Counter()
    server_cost: Dict[str, List[float]] = defaultdict(list)
    for key, u in units.items():
        held_servers: Dict[str, float] = defaultdict(float)
        held_servers_known: Dict[str, bool] = defaultdict(lambda: True)
        if u.lists:
            for name, cost in u.offered.items():
                srv, _ = split_tool(name)
                if cost >= 0:
                    held_servers[srv] += cost
                else:
                    held_servers_known[srv] = False
                held_servers.setdefault(srv, 0.0)
        for srv in held_servers:
            server_hold[srv] += 1
            server_cost[srv].append(held_servers[srv] if held_servers_known[srv] else float("nan"))
        for srv in {split_tool(n)[0] for n in u.called}:
            server_call[srv] += 1
    out_servers = []
    for server, s in servers.items():
        costs = [c for c in server_cost.get(server, []) if c == c]
        row = {"server": server, "tools_offered": len(s["tools_offered"]), "tools_used": len(s["tools_used"]),
               "sessions_holding": server_hold[server], "sessions_calling": server_call[server], "calls": s["calls"],
               "zero_calls_whole_server": bool(server_hold[server]) and not server_call[server] and server != BUILTIN,
               "context_tokens_per_holding_session_median": _tokens(statistics.median(costs)) if costs else None,
               "context_cost_known_for_sessions": len(costs), "tools": sorted(s["tools"].values(),
                                                                            key=lambda t: (-t["calls"], -t["sessions_holding"], t["tool"]))}
        out_servers.append(row)
    out_servers.sort(key=lambda r: (r["server"] == BUILTIN, -r["tools_offered"], r["server"]))
    mcp_servers = [r for r in out_servers if r["server"] != BUILTIN]
    mcp_names_offered = {n for n in holding if n.startswith("mcp__")}
    mcp_names_called_all = {n for n in called_names_all if n.startswith("mcp__")}
    mcp_names_called = mcp_names_called_all & mcp_names_offered
    zero_servers = [r for r in mcp_servers if r["zero_calls_whole_server"]]
    sessions_no_mcp = sum(1 for u in units.values() if not any(n.startswith("mcp__") for n in u.called))
    entry_rows = []
    for entry, r in sorted(by_entry.items(), key=lambda kv: -kv[1]["sessions"]):
        entry_rows.append({"entrypoint": entry, "sessions": r["sessions"], "sessions_with_tool_list": r["with_list"],
                           "called_no_mcp_tool": r["no_mcp_call"], "holding_mcp_tools": r["holding_mcp"],
                           "held_mcp_tools_called_none_of_them": r["held_mcp_none_called"],
                           "tools_held_median": statistics.median(r["held"]) if r["held"] else None,
                           "tools_held_max": max(r["held"]) if r["held"] else None,
                           "held_and_unused_median": statistics.median(r["unused"]) if r["unused"] else None})
    known = unused_cost_known_chars
    return {
        "schema_version": SCHEMA_VERSION,
        "window": {"since": since, "until": until, "basis": "UTC; a call counts when its own time is in the window"},
        "project_filter": {"include": list(projects), "exclude": list(exclude_projects)},
        "subagents_included": bool(include_subagents),
        "files": files,
        "sessions": {"total": len(units), "with_tool_list": len(with_list), "tool_list_missing": no_list,
                     "called_no_mcp_tool": sessions_no_mcp,
                     "called_no_mcp_tool_share": (sessions_no_mcp / len(units)) if units else None,
                     "holding_mcp_tools": holding_mcp_sessions, "held_mcp_tools_called_none_of_them": held_mcp_none_called,
                     "held_mcp_tools_called_none_share": (held_mcp_none_called / holding_mcp_sessions) if holding_mcp_sessions else None,
                     "by_entrypoint": entry_rows,
                     "sub_agents": "a sub-agent file is attributed to its parent session by the session folder name in the path; "
                                   "the session holds the union of its files' tool lists and made the union of their calls"},
        "estate_union_for_comparison": {
            "note": "Distinct names across all sessions. This is NOT a per-session finding: a session only held what it was offered.",
            "mcp_servers": len(mcp_servers), "mcp_tool_names_offered": len(mcp_names_offered),
            "mcp_tool_names_called": len(mcp_names_called),
            "mcp_tool_names_called_but_never_offered": len(mcp_names_called_all - mcp_names_offered),
            "servers_with_zero_calls": len(zero_servers),
            "tool_names_on_zero_call_servers": sum(r["tools_offered"] for r in zero_servers)},
        "servers": out_servers,
        "held_and_unused_context": {
            "estimate_rule": "characters / 4. A tool's cost is its serialized schema when the tool is in the request's tool list, "
                             "else its listing line in the deferred-tools attachment. Deferred schemas cost nothing until loaded, so "
                             "they are not counted. A tool with neither size is counted as unknown, not zero.",
            "held_unused_tool_slots_with_known_size": len(known), "held_unused_tool_slots_size_unknown": unused_cost_unknown,
            "median_tokens_per_slot": _tokens(statistics.median(known)) if known else None,
            "total_tokens_known": _tokens(sum(known)) if known else None,
            "per_session_tokens_median": _tokens(statistics.median(unused_per_session)) if unused_per_session else None,
            "per_session_tokens_max": _tokens(max(unused_per_session)) if unused_per_session else None},
        "top_tools": top_tools,
    }


def to_document(a: dict) -> Document:
    s, f, est = a["sessions"], a["files"], a["estate_union_for_comparison"]
    win = a["window"]
    scope = f"window {win['since'] or 'start'} to {win['until'] or 'end'} (UTC)"
    summary = [
        f"{_n(s['total'], 'session')} ({_n(f['main'], 'session file')}, {_n(f['subagent'], 'sub-agent file')}"
        + ("" if a["subagents_included"] else "; sub-agent files NOT included") + f"); {scope}.",
        f"{_n(s['with_tool_list'], 'session')} {'carries' if s['with_tool_list'] == 1 else 'carry'} a tool list and "
        f"{'is' if s['with_tool_list'] == 1 else 'are'} judged on it; "
        f"{s['tool_list_missing']} carry none (a missing measurement: they are not judged, and not counted as holding nothing).",
        f"{_pct(s['held_mcp_tools_called_none_of_them'], s['holding_mcp_tools'])} of the {_n(s['holding_mcp_tools'], 'session')} that held "
        f"MCP tools called none of them ({s['held_mcp_tools_called_none_of_them']}). Counting every session, "
        f"{_pct(s['called_no_mcp_tool'], s['total'])} ({s['called_no_mcp_tool']} of {s['total']}) called no MCP tool at all.",
    ]
    sections = []
    sections.append(Section("Sessions by entry point", [
        "Each session is judged on the tools it held. The median and maximum below are tools held per session, "
        "which is why a worker that held a short list is not charged with a long one."],
        [Table(["entry point", "sessions", "with tool list", "held MCP tools", "...and called none", "tools held (median)", "(max)", "held and unused (median)"],
               [[r["entrypoint"], r["sessions"], r["sessions_with_tool_list"], r["holding_mcp_tools"],
                 f"{r['held_mcp_tools_called_none_of_them']} ({_pct(r['held_mcp_tools_called_none_of_them'], r['holding_mcp_tools'])})",
                 _num(r["tools_held_median"]), _num(r["tools_held_max"]), _num(r["held_and_unused_median"])] for r in s["by_entrypoint"]],
               numeric=[1, 2, 3, 4, 5, 6, 7])]))
    servers = [r for r in a["servers"] if r["server"] != BUILTIN]
    sections.append(Section("MCP servers: tools offered, tools used", [
        f"Estate view for comparison only: {est['mcp_servers']} MCP servers offered {est['mcp_tool_names_offered']} distinct tool names; "
        f"{est['mcp_tool_names_called']} of them were called (plus {est['mcp_tool_names_called_but_never_offered']} called but never offered); {est['servers_with_zero_calls']} servers had no call in any session that held them "
        f"({est['tool_names_on_zero_call_servers']} tool names). {est['note']}"],
        [Table(["server", "tools offered", "tools used", "sessions holding", "sessions that called", "zero calls",
                "context tokens / holding session"],
               [[r["server"], r["tools_offered"], r["tools_used"], r["sessions_holding"], r["sessions_calling"],
                 "YES" if r["zero_calls_whole_server"] else "", _num(r["context_tokens_per_holding_session_median"], "unknown")]
                for r in servers], numeric=[1, 2, 3, 4, 6])]))
    detail_lines = []
    for r in servers:
        used = [t for t in r["tools"] if t["calls"]]
        unused = [t for t in r["tools"] if not t["calls"] and t["sessions_holding"]]
        if r["zero_calls_whole_server"]:
            names = ", ".join(t["tool"] for t in unused[: a["top_tools"]])
            more = len(unused) - a["top_tools"]
            detail_lines.append(f"{r['server']}: whole server never called. {len(unused)} tools held by {r['sessions_holding']} sessions"
                                f" ({names}{', and ' + str(more) + ' more' if more > 0 else ''}).")
        else:
            usedtxt = ", ".join(f"{t['tool']} ({_n(t['calls'], 'call')}, {_n(t['sessions_calling'], 'session')})" for t in used[: a["top_tools"]])
            more_used = len(used) - a["top_tools"]
            if unused:
                names = ", ".join(t["tool"] for t in unused[:5])
                tail = f"; {_n(len(unused), 'other tool')} held and never called ({names}{', ...' if len(unused) > 5 else ''})"
            else:
                tail = ""
            detail_lines.append(f"{r['server']}: used {usedtxt}{', and ' + str(more_used) + ' more' if more_used > 0 else ''}{tail}.")
    sections.append(Section("Per-tool detail, grouped by server", detail_lines))
    built = next((r for r in a["servers"] if r["server"] == BUILTIN), None)
    if built:
        unused_b = [t for t in built["tools"] if not t["calls"] and t["sessions_holding"]]
        sections.append(Section("Built-in and other non-MCP tools", [
            f"{built['tools_offered']} offered, {built['tools_used']} used. Held and never called in any session: "
            + (", ".join(t["tool"] for t in unused_b[:20]) + (f", and {len(unused_b) - 20} more" if len(unused_b) > 20 else "")
               if unused_b else "none") + "."]))
    c = a["held_and_unused_context"]
    sections.append(Section("What the held-and-unused tools cost in context", [
        (f"Across sessions, {c['held_unused_tool_slots_with_known_size']:,} held-and-unused tool slots have a known size, totalling about "
         f"{c['total_tokens_known']:,} tokens. Per session: median {c['per_session_tokens_median']:,} tokens, largest "
         f"{c['per_session_tokens_max']:,}; {c['held_unused_tool_slots_size_unknown']:,} slots have no "
         "size in the transcript and are not counted."
         if c["held_unused_tool_slots_with_known_size"] else "No size is recorded in these transcripts for held-and-unused tools."),
        "How it is estimated: " + c["estimate_rule"]]))
    sections += skill_sections(a, a["top_tools"] * 3) + agent_sections(a, a["top_tools"] * 3)
    footer = ["Tool, server, skill and agent type names only: no argument value or prompt text is read into this report.",
              "A tool, skill or agent type never used here may be needed in a window not covered. Audit more sessions before removing one."]
    return Document("Tools held and never used, per session", summary, sections, footer)


def _n(count, word):
    return f"{count} {word}" + ("" if count == 1 else "s")


def _num(value, fallback="-"):
    if value is None:
        return fallback
    return f"{value:g}" if isinstance(value, float) else str(value)
