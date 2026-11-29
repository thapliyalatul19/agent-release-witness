# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Skills and agent types held and never used, per session, from Claude Code session transcripts.

Same judgement as the tool audit in ``sessions.py``: a session is charged only with what it was offered.
A transcript records the skill listing and the agent-type listing offered at start, every ``Skill`` call
(with the skill name), every ``Agent`` / ``Task`` dispatch (with the agent type and whether it was refused)
and the slash commands the user typed. A slash command that names a listed skill counts as a use and is
reported apart from the agent's own ``Skill`` calls.

Reading rules (all stated in the report):

* A skill is "invoked" in a session when a ``Skill`` call names it (exact name, or the part after the last
  colon when that part is unique among the session's listed names) or the user typed ``/name`` for it. A
  slash command that is not a listed skill (``/clear`` and the like) is ignored.
* A dispatch is "refused" when its result errored and the error was a hook block, a permission denial or a
  harness rule (not a failure of the work itself, not a cancelled sibling).
* Listing size is characters; tokens are characters / 3.6, an estimate for prose listings (the tool audit
  uses 4 for JSON schemas).
* ``--exempt-skill`` marks skills that are rare on purpose: they are never reported as unused.

Only skill names, agent type names and counts are read into the report.
"""

from __future__ import annotations

import statistics
from collections import Counter, defaultdict
from typing import Dict, Iterable, List, Optional, Set

from agent_release_witness.traces.error_classes import HARNESS, HOOK_BLOCK, PERMISSION
from agent_release_witness.traces.sections import Section, Table
from agent_release_witness.traces.session_scan import AGENT_TOOLS

LISTING_CHARS_PER_TOKEN = 3.6
DEFAULT_REFUSED_RATE = 0.9
DEFAULT_REFUSED_MIN = 5
DEFAULT_SUBSTANTIVE_CALLS = 5
_REFUSAL_CLASSES = (HOOK_BLOCK, PERMISSION, HARNESS)
_NOT_ABOUT_THE_TYPE = ("sibling_cancelled", "cancelled")
LOCAL = "(local, no pack prefix)"


def tokens(chars: float) -> int:
    return int(round(chars / LISTING_CHARS_PER_TOKEN))


def pack_of(skill: str) -> str:
    return skill.split(":", 1)[0] if ":" in skill else LOCAL


class ListingState:
    """What one session (main file plus sub-agent files) was offered and did, for skills and agent types."""

    __slots__ = ("skills", "skill_chars", "skill_unattributed", "has_skills", "agents", "builtin", "agent_chars",
                 "agent_type_chars", "has_agents", "skill_calls", "skill_errors", "slash", "agent_calls",
                 "agent_refused", "agent_errored", "tool_calls")

    def __init__(self):
        self.skills: Dict[str, int] = {}
        self.skill_chars = 0
        self.skill_unattributed = 0
        self.has_skills = False
        self.agents: Set[str] = set()
        self.builtin: Set[str] = set()
        self.agent_chars = 0
        self.agent_type_chars: Dict[str, int] = {}
        self.has_agents = False
        self.skill_calls: Counter = Counter()
        self.skill_errors: Counter = Counter()
        self.slash: Counter = Counter()
        self.agent_calls: Counter = Counter()
        self.agent_refused: Counter = Counter()
        self.agent_errored: Counter = Counter()
        self.tool_calls = 0

    def absorb(self, scan) -> None:
        if scan.skill_listings:
            self.has_skills = True
            total = unattributed = 0
            for listing in scan.skill_listings:
                total += listing.total_chars
                unattributed += listing.unattributed_chars
                for name in listing.names:
                    self.skills[name] = max(self.skills.get(name, 0), listing.chars_by_name.get(name, 0))
            self.skill_chars = max(self.skill_chars, total)
            self.skill_unattributed = max(self.skill_unattributed, unattributed)
        if scan.agent_listings:
            self.has_agents = True
            listed: Set[str] = set()
            total = 0
            for listing in scan.agent_listings:
                listed.update(listing.added)
                listed.difference_update(listing.removed)
                self.builtin.update(listing.builtin)
                total += listing.total_chars
                for name, size in listing.chars_by_type.items():
                    self.agent_type_chars[name] = max(self.agent_type_chars.get(name, 0), size)
            self.agents |= listed
            self.agent_chars = max(self.agent_chars, total)
        for name in scan.slash_commands:
            if name:
                self.slash[name] += 1
        for call in scan.calls:
            self.tool_calls += 1
            if call.name == "Skill" and call.label:
                self.skill_calls[call.label] += 1
                if call.is_error is True:
                    self.skill_errors[call.label] += 1
            elif call.name in AGENT_TOOLS and call.label:
                self.agent_calls[call.label] += 1
                if call.is_error is True:
                    self.agent_errored[call.label] += 1
                    cl = call.classification
                    if cl is not None and cl.error_class in _REFUSAL_CLASSES and cl.subtype not in _NOT_ABOUT_THE_TYPE:
                        self.agent_refused[call.label] += 1


def _resolver(listed: Iterable[str]):
    names = set(listed)
    by_base: Dict[str, List[str]] = defaultdict(list)
    for n in names:
        by_base[n.split(":")[-1]].append(n)

    def resolve(name: str) -> Optional[str]:
        if name in names:
            return name
        found = by_base.get(name.split(":")[-1])
        return found[0] if found and len(found) == 1 else None
    return resolve


def _med(values):
    return statistics.median(values) if values else None


def _rate(part, whole):
    return (part / whole) if whole else None


def roll_up(states: Dict[str, ListingState], entrypoints: Dict[str, str], exempt: Iterable[str] = (),
            refused_rate: float = DEFAULT_REFUSED_RATE, refused_min: int = DEFAULT_REFUSED_MIN,
            substantive_calls: int = DEFAULT_SUBSTANTIVE_CALLS) -> dict:
    exempt_set = {e for e in exempt if e}
    return {"skills": _skills(states, entrypoints, exempt_set, substantive_calls),
            "agent_types": _agent_types(states, refused_rate, refused_min)}


def _skills(states, entrypoints, exempt, substantive_calls) -> dict:
    holders = {k: s for k, s in states.items() if s.has_skills}
    listed_sessions: Counter = Counter()
    agent_sessions: Counter = Counter()
    slash_sessions: Counter = Counter()
    used_sessions: Counter = Counter()
    agent_calls: Counter = Counter()
    errored: Counter = Counter()
    chars_seen: Dict[str, List[int]] = defaultdict(list)
    used_by_unit: Dict[str, Set[str]] = {}
    any_skill = {}
    not_listed_calls = 0
    for key, s in holders.items():
        resolve = _resolver(s.skills)
        by_agent: Set[str] = set()
        for name, n in s.skill_calls.items():
            hit = resolve(name)
            if hit is None:
                not_listed_calls += n
                continue
            by_agent.add(hit)
            agent_calls[hit] += n
            errored[hit] += s.skill_errors.get(name, 0)
        by_slash = {hit for hit in (resolve(n) for n in s.slash) if hit}
        used_by_unit[key] = by_agent | by_slash
        any_skill[key] = bool(sum(s.skill_calls.values())) or bool(by_slash)
        for name, size in s.skills.items():
            listed_sessions[name] += 1
            chars_seen[name].append(size)
        for name in by_agent:
            agent_sessions[name] += 1
        for name in by_slash:
            slash_sessions[name] += 1
        for name in used_by_unit[key]:
            used_sessions[name] += 1
    distinct = sorted(listed_sessions)
    never = [n for n in distinct if not used_sessions[n]]
    never_reported = [n for n in never if n not in exempt]
    exempt_listed = [n for n in distinct if n in exempt]
    rows = []
    for n in distinct:
        rows.append({"skill": n, "pack": pack_of(n), "listed_in_sessions": listed_sessions[n],
                     "invoked_by_agent_in_sessions": agent_sessions[n], "invoked_by_slash_in_sessions": slash_sessions[n],
                     "invoked_in_sessions": used_sessions[n], "agent_calls": agent_calls[n], "errored_calls": errored[n],
                     "listing_chars_median": _med(chars_seen[n]), "exempt": n in exempt,
                     "never_invoked": n in never_reported})
    rows.sort(key=lambda r: (not r["never_invoked"], -(r["listing_chars_median"] or 0) * r["listed_in_sessions"], r["skill"]))
    packs: Dict[str, dict] = {}
    for r in rows:
        p = packs.setdefault(r["pack"], {"pack": r["pack"], "skills_listed": 0, "skills_invoked": 0, "never_invoked": 0,
                                         "exempt": 0, "listing_chars_median_total": 0.0, "never_invoked_chars_median_total": 0.0})
        p["skills_listed"] += 1
        p["skills_invoked"] += 1 if r["invoked_in_sessions"] else 0
        p["never_invoked"] += 1 if r["never_invoked"] else 0
        p["exempt"] += 1 if r["exempt"] else 0
        p["listing_chars_median_total"] += r["listing_chars_median"] or 0
        if r["never_invoked"]:
            p["never_invoked_chars_median_total"] += r["listing_chars_median"] or 0
    pack_rows = sorted(packs.values(), key=lambda p: (-p["never_invoked"], p["pack"]))
    sizes = [s.skill_chars for s in holders.values()]
    counts = [len(s.skills) for s in holders.values()]
    unused_in_session = []
    unused_anywhere = []
    for key, s in holders.items():
        used = used_by_unit[key]
        unused_in_session.append(sum(c for n, c in s.skills.items() if n not in used and n not in exempt))
        unused_anywhere.append(sum(c for n, c in s.skills.items() if n in set(never_reported)))
    unattributed = sum(s.skill_unattributed for s in holders.values())
    all_chars = sum(sizes)
    substantive = {k: s for k, s in holders.items() if s.tool_calls >= substantive_calls}
    by_entry: Dict[str, dict] = {}
    for key, s in holders.items():
        e = by_entry.setdefault(entrypoints.get(key) or "(entrypoint not recorded)",
                                {"entrypoint": entrypoints.get(key) or "(entrypoint not recorded)", "sessions": 0, "any_skill": 0})
        e["sessions"] += 1
        e["any_skill"] += 1 if any_skill[key] else 0
    n_any = sum(1 for v in any_skill.values() if v)
    n_slash_only = sum(1 for key, s in holders.items() if any_skill[key] and not sum(s.skill_calls.values()))
    n_agent = sum(1 for s in holders.values() if sum(s.skill_calls.values()))
    sub_any = sum(1 for k in substantive if any_skill[k])
    return {
        "sessions_with_listing": len(holders), "sessions_without_listing": len(states) - len(holders),
        "distinct_listed": len(distinct), "invoked_at_least_once": len(distinct) - len(never),
        "never_invoked": len(never_reported), "never_invoked_names": never_reported, "exempt_listed": exempt_listed,
        "sessions_invoking_any": n_any, "sessions_invoking_any_share": _rate(n_any, len(holders)),
        "sessions_invoking_via_agent_call": n_agent, "sessions_invoking_via_slash_only": n_slash_only,
        "substantive_min_tool_calls": substantive_calls, "substantive_sessions": len(substantive),
        "substantive_sessions_invoking_any": sub_any, "substantive_share": _rate(sub_any, len(substantive)),
        "by_entrypoint": sorted(by_entry.values(), key=lambda e: -e["sessions"]),
        "invoked_but_not_listed_calls": not_listed_calls,
        "listing_size": {
            "rule": f"characters of the skill_listing records; tokens = characters / {LISTING_CHARS_PER_TOKEN:g} (an estimate); "
                    "a listing line that continues the previous skill is charged to it",
            "chars_median": _med(sizes), "chars_max": max(sizes) if sizes else None,
            "tokens_median": tokens(_med(sizes)) if sizes else None, "tokens_max": tokens(max(sizes)) if sizes else None,
            "skills_listed_median": _med(counts),
            "unused_in_the_session_chars_median": _med(unused_in_session),
            "unused_in_the_session_tokens_median": tokens(_med(unused_in_session)) if unused_in_session else None,
            "never_invoked_anywhere_chars_median": _med(unused_anywhere),
            "never_invoked_anywhere_tokens_median": tokens(_med(unused_anywhere)) if unused_anywhere else None,
            "unattributed_chars_share": _rate(unattributed, all_chars)},
        "rows": rows, "by_pack": pack_rows,
    }


def _agent_types(states, refused_rate, refused_min) -> dict:
    holders = {k: s for k, s in states.items() if s.has_agents}
    listed_sessions: Counter = Counter()
    dispatched_sessions: Counter = Counter()
    dispatches: Counter = Counter()
    refused: Counter = Counter()
    errored: Counter = Counter()
    builtin: Set[str] = set()
    chars_seen: Dict[str, List[int]] = defaultdict(list)
    unlisted = 0
    for s in holders.values():
        builtin |= s.builtin
        for t in s.agents:
            listed_sessions[t] += 1
            if t in s.agent_type_chars:
                chars_seen[t].append(s.agent_type_chars[t])
        for t, n in s.agent_calls.items():
            if t in s.agents:
                dispatched_sessions[t] += 1
                dispatches[t] += n
                refused[t] += s.agent_refused.get(t, 0)
                errored[t] += s.agent_errored.get(t, 0)
            else:
                unlisted += n
    types = sorted(listed_sessions)
    rows = []
    for t in types:
        rows.append({"agent_type": t, "builtin": t in builtin, "listed_in_sessions": listed_sessions[t],
                     "dispatched_in_sessions": dispatched_sessions[t], "dispatches": dispatches[t], "refused": refused[t],
                     "refused_rate": _rate(refused[t], dispatches[t]), "errored": errored[t],
                     "listing_chars_median": _med(chars_seen[t])})
    rows.sort(key=lambda r: (-(r["dispatches"] > 0), -r["dispatches"], r["agent_type"]))
    never = [r["agent_type"] for r in rows if not r["dispatches"]]
    always = [r["agent_type"] for r in rows if r["dispatches"] >= refused_min and r["refused_rate"] is not None
              and r["refused_rate"] >= refused_rate]
    sizes = [s.agent_chars for s in holders.values()]
    unused = []
    for s in holders.values():
        unused.append(sum(c for t, c in s.agent_type_chars.items() if not s.agent_calls.get(t)))
    return {
        "sessions_with_listing": len(holders), "sessions_without_listing": len(states) - len(holders),
        "distinct_listed": len(types), "builtin_listed": sum(1 for t in types if t in builtin),
        "dispatched_at_least_once": len(types) - len(never), "never_dispatched": len(never), "never_dispatched_names": never,
        "always_refused": always, "refused_rate_threshold": refused_rate, "refused_min_dispatches": refused_min,
        "dispatches_of_types_not_listed": unlisted,
        "listing_size": {"rule": f"characters of the agent_listing_delta lines; tokens = characters / {LISTING_CHARS_PER_TOKEN:g} (an estimate)",
                         "chars_median": _med(sizes), "chars_max": max(sizes) if sizes else None,
                         "tokens_median": tokens(_med(sizes)) if sizes else None,
                         "never_dispatched_in_the_session_chars_median": _med(unused),
                         "never_dispatched_in_the_session_tokens_median": tokens(_med(unused)) if unused else None},
        "rows": rows,
    }


# ----------------------------------------------------------------------------------------------
# Document sections


def _pct(part, whole, digits=1):
    return "-" if not whole else f"{100.0 * part / whole:.{digits}f}%"


def _n(count, word):
    return f"{count} {word}" + ("" if count == 1 else "s")


def _fmt(value, spec=",.0f"):
    return "-" if value is None else format(value, spec)


def skill_sections(a: dict, top: int) -> List[Section]:
    s = a["skills"]
    if not s["sessions_with_listing"]:
        return []
    size = s["listing_size"]
    lines = [
        f"{_n(s['sessions_with_listing'], 'session')} carry a skill listing and are judged on it; {s['sessions_without_listing']} carry none "
        "(a missing measurement, not an empty listing).",
        f"{s['distinct_listed']} distinct skills were listed; {s['invoked_at_least_once']} were invoked at least once; "
        f"{s['never_invoked']} never were" + (f" (plus {len(s['exempt_listed'])} exempt)" if s["exempt_listed"] else "") + ".",
        f"{_pct(s['sessions_invoking_any'], s['sessions_with_listing'])} of those sessions ({s['sessions_invoking_any']}) invoked any skill: "
        f"{s['sessions_invoking_via_agent_call']} through the agent's own Skill calls, {s['sessions_invoking_via_slash_only']} only by the user's slash command. "
        f"Among the {_n(s['substantive_sessions'], 'session')} with at least {s['substantive_min_tool_calls']} tool calls: {_pct(s['substantive_sessions_invoking_any'], s['substantive_sessions'])}.",
        f"Listing size per session: median {_fmt(size['chars_median'])} characters (about {_fmt(size['tokens_median'])} tokens), largest {_fmt(size['chars_max'])}. "
        f"The part a session never used: median {_fmt(size['unused_in_the_session_chars_median'])} characters (about "
        f"{_fmt(size['unused_in_the_session_tokens_median'])} tokens); the part no session used in the window: median "
        f"{_fmt(size['never_invoked_anywhere_chars_median'])} characters (about {_fmt(size['never_invoked_anywhere_tokens_median'])} tokens).",
        "How it is estimated: " + size["rule"] + ".",
    ]
    if s["invoked_but_not_listed_calls"]:
        lines.append(f"{_n(s['invoked_but_not_listed_calls'], 'Skill call')} named a skill that the session's listing does not carry; they are not counted above.")
    tables = [
        Table(["entry point", "sessions with listing", "invoked any skill", "share"],
              [[e["entrypoint"], e["sessions"], e["any_skill"], _pct(e["any_skill"], e["sessions"])] for e in s["by_entrypoint"]],
              numeric=[1, 2, 3]),
        Table(["pack", "skills listed", "invoked", "never invoked", "exempt", "listing chars (never invoked)"],
              [[p["pack"], p["skills_listed"], p["skills_invoked"], p["never_invoked"], p["exempt"],
                _fmt(p["never_invoked_chars_median_total"])] for p in s["by_pack"]], numeric=[1, 2, 3, 4, 5]),
        Table(["skill never invoked", "listed in sessions", "listing chars"],
              [[r["skill"], r["listed_in_sessions"], _fmt(r["listing_chars_median"])] for r in s["rows"] if r["never_invoked"]][:top],
              note=(f"The {top} largest of {s['never_invoked']} are shown; the JSON has every one." if s["never_invoked"] > top else None),
              numeric=[1, 2]),
        Table(["skill invoked", "sessions listed", "by agent", "by slash command", "agent calls", "errored"],
              [[r["skill"], r["listed_in_sessions"], r["invoked_by_agent_in_sessions"], r["invoked_by_slash_in_sessions"],
                r["agent_calls"], r["errored_calls"]]
               for r in sorted((r for r in s["rows"] if r["invoked_in_sessions"]), key=lambda r: (-r["invoked_in_sessions"], r["skill"]))][:top],
              numeric=[1, 2, 3, 4, 5]),
    ]
    if s["exempt_listed"]:
        lines.append("Exempt (kept on purpose, never reported as unused): " + ", ".join(s["exempt_listed"][:top]) + ".")
    return [Section("Skills held and never used", lines, tables)]


def agent_sections(a: dict, top: int) -> List[Section]:
    g = a["agent_types"]
    if not g["sessions_with_listing"]:
        return []
    size = g["listing_size"]
    lines = [
        f"{_n(g['sessions_with_listing'], 'session')} carry an agent-type listing; {g['sessions_without_listing']} carry none.",
        f"{g['distinct_listed']} agent types were listed ({g['builtin_listed']} built in); {g['dispatched_at_least_once']} were dispatched at least once; "
        f"{g['never_dispatched']} never were.",
        f"Listing size per session: median {_fmt(size['chars_median'])} characters (about {_fmt(size['tokens_median'])} tokens); the part for types "
        f"the session never dispatched: median {_fmt(size['never_dispatched_in_the_session_chars_median'])} characters "
        f"(about {_fmt(size['never_dispatched_in_the_session_tokens_median'])} tokens). How it is estimated: " + size["rule"] + ".",
    ]
    if g["always_refused"]:
        lines.append(f"Offered but always refused (at least {_pct(g['refused_rate_threshold'], 1, 0)} of at least {g['refused_min_dispatches']} dispatches refused "
                     "by a hook, a permission or a harness rule): " + ", ".join(g["always_refused"]) + ".")
    else:
        lines.append(f"No listed agent type was refused in {_pct(g['refused_rate_threshold'], 1, 0)} or more of at least {g['refused_min_dispatches']} dispatches.")
    if g["dispatches_of_types_not_listed"]:
        lines.append(f"{_n(g['dispatches_of_types_not_listed'], 'dispatch')} named a type the session's listing does not carry; they are not counted per type.")
    never = [r for r in g["rows"] if not r["dispatches"]]
    tables = [Table(["agent type", "built in", "listed in sessions", "dispatched in sessions", "dispatches", "refused", "refused share"],
                    [[r["agent_type"], "yes" if r["builtin"] else "", r["listed_in_sessions"], r["dispatched_in_sessions"], r["dispatches"],
                      r["refused"], "-" if r["refused_rate"] is None else _pct(r["refused"], r["dispatches"], 0)] for r in g["rows"]][:max(top, 30)],
                    note=(f"{len(never)} listed types were never dispatched." if never else None), numeric=[2, 3, 4, 5, 6])]
    return [Section("Agent types held and never dispatched", lines, tables)]
