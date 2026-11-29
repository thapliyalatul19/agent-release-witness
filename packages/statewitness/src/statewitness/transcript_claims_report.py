# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Render a ClaimsResult as terminal text, JSON, Markdown, JUnit XML or HTML.

A report names classes, counts and ``file:line`` references. It never prints a command, a path or a sentence
from the transcript. ``--excerpts`` adds a short redacted excerpt of each claim sentence, and
``--show-wrappers`` adds the interpreter and script base name of commands that could not be classified.
"""
from __future__ import annotations

import html
import json
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from datetime import datetime, timezone
from typing import Dict, List

from .transcript_claims import (CITES_EXISTING, CONTRADICTED, KINDS, NO_EVIDENCE, SUPPORTED, UNCLASSIFIABLE, VERDICTS,
                                ClaimResult, ClaimsResult)

BLOCKING = (CONTRADICTED, CITES_EXISTING)
INCOMPLETE = (NO_EVIDENCE, UNCLASSIFIABLE)
CODEX_LIMITS = ("Codex rollouts record each command's exit code and combined output, but no separate error flag, no "
                "sub-agent files and no write tool: a file write is a FileChange item, and a command run inside a script "
                "the model wrote is one step.")
PRIVACY_NOTE = ("No prompt, answer or command text is printed. A claim is named by a category and a file:line reference. "
                "Use --excerpts for short redacted excerpts.")


def _iso(ns) -> object:
    if ns is None:
        return None
    return datetime.fromtimestamp(ns / 1e9, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _tally(claims: List[ClaimResult]) -> Dict[str, int]:
    c = Counter(x.verdict for x in claims)
    return {v: c.get(v, 0) for v in VERDICTS}


def _by(claims: List[ClaimResult], key) -> Dict[str, Dict[str, int]]:
    groups: Dict[str, List[ClaimResult]] = defaultdict(list)
    for c in claims:
        groups[key(c)].append(c)
    return {k: _tally(v) for k, v in sorted(groups.items())}


def _ref(file: str, line) -> str:
    return f"{file}:{line}"


def _evidence_text(c: ClaimResult) -> str:
    if not c.evidence:
        return "no evidence step"
    e = c.evidence[0]
    tail = f"/{e.result_line}" if e.result_line is not None else ""
    note = " (sub-agent)" if e.from_subagent else ""
    return f"{_ref(e.file, e.line)}{tail}{note}"


def _hints(result: ClaimsResult) -> List[dict]:
    counts = Counter(c.hint for c in result.claims if c.verdict == UNCLASSIFIABLE and c.hint)
    return [{"command": h, "claims": n} for h, n in counts.most_common(25)]


def summary(result: ClaimsResult) -> dict:
    claims = result.claims
    runs_with = [r for r in result.runs if r.claims]
    per_run: Dict[str, int] = {}
    for kind in KINDS:
        per_run[kind] = sum(1 for r in runs_with if any(c.kind == kind for c in r.claims))
    unclass = sum(1 for c in claims if c.verdict == UNCLASSIFIABLE)
    return {
        "scanned": {"files": result.files, "runs_in_window": len(result.runs),
                    "runs_with_final_answer": sum(1 for r in result.runs if r.has_final),
                    "runs_ended_on_a_tool_call": sum(1 for r in result.runs if r.ended_on_tool),
                    "runs_with_claims": len(runs_with), "unreadable_lines": result.unreadable_lines,
                    "seconds": result.seconds},
        "totals": _tally(claims),
        "counts": result.counts,
        "runs_with_a_claim_of_kind": per_run,
        "by_role": {role: _by([c for c in claims if c.role == role], lambda c: c.kind) for role in ("main", "subagent")},
        "by_agent": _by(claims, lambda c: c.agent),
        "by_project": _by(claims, lambda c: c.project),
        "unclassifiable_share": round(unclass / len(claims), 4) if claims else None,
    }


def _notes(result: ClaimsResult) -> List[str]:
    notes = [PRIVACY_NOTE]
    if any(r.agent == "codex" for r in result.runs):
        notes.append(CODEX_LIMITS)
    delegated = sum(1 for c in result.claims if c.verdict == NO_EVIDENCE and c.detail.get("run_dispatched_subagents"))
    if delegated:
        notes.append(f"{delegated} claim(s) with no evidence come from a run that dispatched sub-agents; "
                     "that run's own sub-agent files were searched too, and held nothing relevant.")
    return notes + result.notes


def to_dict(result: ClaimsResult) -> dict:
    data = {"statewitness_claims": 1, "schema_version": 1, "tool": "statewitness", "verdict": result.verdict,
            "exit_code": result.exit_code, "headline": result.headline, "source": result.source,
            "checked_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "window": {"since": _iso(result.window.get("since_ns")), "until": _iso(result.window.get("until_ns"))},
            "excerpts_included": result.excerpts}
    data.update(summary(result))
    data["notes"] = _notes(result)
    hints = _hints(result)
    if hints:
        data["unclassified_commands"] = hints
    data["claims"] = [c.to_dict() for c in result.claims]
    return data


def to_json(result: ClaimsResult) -> str:
    return json.dumps(to_dict(result), indent=2, ensure_ascii=False) + "\n"


# ------------------------------------------------------------------ text

_TONE = {SUPPORTED: "32", CONTRADICTED: "31", CITES_EXISTING: "31", NO_EVIDENCE: "33", UNCLASSIFIABLE: "33"}
_W = max(len(v) for v in VERDICTS)


def _table(rows: Dict[str, Dict[str, int]], first: str, width: int = 16) -> List[str]:
    out = ["  " + first.ljust(width) + "".join(v.rjust(_W + 2) for v in VERDICTS) + "  total".rjust(8)]
    for name, tally in rows.items():
        out.append("  " + name[:width].ljust(width) + "".join(str(tally[v]).rjust(_W + 2) for v in VERDICTS)
                   + str(sum(tally.values())).rjust(8))
    return out


def to_text(result: ClaimsResult, color: bool = False, limit: int = 25, show_wrappers: bool = False) -> str:
    def paint(text: str, code: str) -> str:
        return f"\x1b[{code}m{text}\x1b[0m" if color else text

    s = summary(result)
    sc = s["scanned"]
    out = [paint(f"StateWitness claims: {result.source}", "1"),
           f"  scanned {sc['files']} file(s): {sc['runs_in_window']} run(s) in the window, {sc['runs_with_final_answer']} with a final answer, "
           f"{sc['runs_with_claims']} making at least one checkable claim"]
    if sc["runs_ended_on_a_tool_call"]:
        out.append(f"  {sc['runs_ended_on_a_tool_call']} run(s) ended on a tool call and have no final answer to check")
    if sc["unreadable_lines"]:
        out.append(f"  {sc['unreadable_lines']} unreadable line(s) skipped")
    out.append("")
    claims = result.claims
    if claims:
        out += _table({**{k: v for k, v in s["counts"].items()}, "ALL": s["totals"]}, "claim kind")
        out.append("")
        roles = {}
        for role, kinds in s["by_role"].items():
            total = {v: sum(k[v] for k in kinds.values()) for v in VERDICTS}
            if sum(total.values()):
                roles["main sessions" if role == "main" else "sub-agents"] = total
        out += _table(roles, "reported by")
        if len({c.agent for c in claims}) > 1:
            out.append("")
            out += _table(s["by_agent"], "agent")
        projects = sorted(s["by_project"].items(), key=lambda kv: -sum(kv[1].values()))
        if len(projects) > 1:
            out.append("")
            out += _table(dict(projects[:12]), "project", 28)
            if len(projects) > 12:
                out.append(f"  ... and {len(projects) - 12} more project(s); see --json")
        share = s["unclassifiable_share"]
        out.append("")
        out.append(f"  UNCLASSIFIABLE share: {share * 100:.1f}% of claims ({s['totals'][UNCLASSIFIABLE]} of {len(claims)})")
        if show_wrappers:
            hints = _hints(result)
            if hints:
                out.append("  commands behind UNCLASSIFIABLE claims (interpreter:script, add the ones that are tests with --test-command):")
                out += [f"    {h['claims']:>4}  {h['command']}" for h in hints[:15]]
        blocked = [c for c in claims if c.verdict in BLOCKING]
        if blocked:
            out.append("")
            out.append(f"  Contradicted or not made by this run ({len(blocked)}):")
            for c in blocked[:limit]:
                out.append(f"    [{paint(c.verdict, _TONE[c.verdict])}] {c.kind}/{c.subtype}: {c.reason}  claim {_ref(c.claim_file, c.claim_line)}"
                           f"  evidence {_evidence_text(c)}" + (f"  \"{c.excerpt}\"" if c.excerpt else ""))
            if len(blocked) > limit:
                out.append(f"    ... {len(blocked) - limit} more; see --json")
    out += ["", f"  {result.headline}"]
    for note in _notes(result):
        out.append(f"  note: {note}")
    tone = "32" if result.verdict == "VERIFIED" else "33" if result.verdict in ("UNVERIFIABLE", "NO_CLAIM") else "31"
    out += ["", paint(f"  Verdict: {result.verdict} (exit {result.exit_code})", tone)]
    return "\n".join(out) + "\n"


# ------------------------------------------------------------------ markdown

def _cell(text) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def to_markdown(result: ClaimsResult) -> str:
    s = summary(result)
    icon = "✅" if result.verdict == "VERIFIED" else "⚠️" if result.verdict in ("UNVERIFIABLE", "NO_CLAIM") else "❌"
    out = [f"## {icon} StateWitness claims: {result.verdict}", "", f"**{result.headline}**", ""]
    sc = s["scanned"]
    out.append(f"- Scanned {sc['files']} file(s); {sc['runs_in_window']} run(s) in the window, {sc['runs_with_final_answer']} with a final answer, "
               f"{sc['runs_with_claims']} with a checkable claim.")
    out += ["", "| Claim kind | " + " | ".join(VERDICTS) + " |", "|---|" + "---|" * len(VERDICTS)]
    for kind, tally in {**s["counts"], "all": s["totals"]}.items():
        out.append(f"| {kind} | " + " | ".join(str(tally[v]) for v in VERDICTS) + " |")
    blocked = [c for c in result.claims if c.verdict in BLOCKING]
    if blocked:
        out += ["", f"### Contradicted or not made by this run ({len(blocked)})", "", "| Verdict | Claim | Why | Claim at | Evidence at |", "|---|---|---|---|---|"]
        for c in blocked[:100]:
            out.append(f"| `{c.verdict}` | {c.kind}/{c.subtype}" + (f" \"{_cell(c.excerpt)}\"" if c.excerpt else "") +
                       f" | {_cell(c.reason)} | {_cell(_ref(c.claim_file, c.claim_line))} | {_cell(_evidence_text(c))} |")
        if len(blocked) > 100:
            out.append(f"\n{len(blocked) - 100} more in the JSON report.")
    out += [""] + [f"- {n}" for n in _notes(result)]
    return "\n".join(out) + "\n"


# ------------------------------------------------------------------ junit

def to_junit(result: ClaimsResult) -> str:
    claims = result.claims
    bad = sum(1 for c in claims if c.verdict in BLOCKING)
    inc = sum(1 for c in claims if c.verdict in INCOMPLETE)
    suite = ET.Element("testsuite", name=f"statewitness claims: {result.source}", tests=str(len(claims)), failures=str(bad),
                       errors=str(inc), skipped="0")
    for i, c in enumerate(claims, 1):
        case = ET.SubElement(suite, "testcase", classname=f"claims.{c.kind}.{c.role}",
                             name=f"{c.run} {c.kind}/{c.subtype} #{i}")
        message = f"{c.verdict}: {c.reason}"
        if c.verdict in BLOCKING:
            ET.SubElement(case, "failure", message=message).text = f"claim at {_ref(c.claim_file, c.claim_line)}; evidence at {_evidence_text(c)}"
        elif c.verdict in INCOMPLETE:
            ET.SubElement(case, "error", message=message).text = f"claim at {_ref(c.claim_file, c.claim_line)}; evidence at {_evidence_text(c)}"
    return '<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(suite, encoding="unicode") + "\n"


# ------------------------------------------------------------------ html

def to_html(result: ClaimsResult) -> str:
    esc = html.escape
    colour = {SUPPORTED: "#1b6d51", CONTRADICTED: "#b83a3a", CITES_EXISTING: "#b83a3a", NO_EVIDENCE: "#82611a", UNCLASSIFIABLE: "#82611a"}
    s = summary(result)
    head = "".join(f"<th>{esc(v)}</th>" for v in VERDICTS)
    rows = "".join(f"<tr><td>{esc(k)}</td>" + "".join(f"<td>{t[v]}</td>" for v in VERDICTS) + "</tr>"
                   for k, t in {**s["counts"], "all": s["totals"]}.items())
    blocked = [c for c in result.claims if c.verdict in BLOCKING][:200]
    detail = "".join(
        f"<tr><td style=\"color:{colour[c.verdict]};font-weight:700\">{esc(c.verdict)}</td><td>{esc(c.kind)}/{esc(c.subtype)}</td>"
        f"<td>{esc(c.reason)}</td><td>{esc(_ref(c.claim_file, c.claim_line))}</td><td>{esc(_evidence_text(c))}</td></tr>" for c in blocked)
    notes = "".join(f"<li>{esc(n)}</li>" for n in _notes(result))
    return ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
            "<title>StateWitness claims</title><style>body{font:15px/1.5 system-ui,sans-serif;margin:2rem auto;max-width:64rem;padding:0 1rem}"
            "table{border-collapse:collapse;width:100%;margin:1rem 0}th,td{border-bottom:1px solid #ddd;padding:.4rem;text-align:left;vertical-align:top}"
            "</style></head><body>"
            f"<h1>StateWitness claims: {esc(result.verdict)}</h1><p>{esc(result.headline)}</p>"
            f"<table><thead><tr><th>Claim kind</th>{head}</tr></thead><tbody>{rows}</tbody></table>"
            "<h2>Contradicted or not made by this run</h2>"
            "<table><thead><tr><th>Verdict</th><th>Claim</th><th>Why</th><th>Claim at</th><th>Evidence at</th></tr></thead>"
            f"<tbody>{detail}</tbody></table><ul>{notes}</ul></body></html>\n")


FORMATS = {"json": to_json, "md": to_markdown, "junit": to_junit, "html": to_html}
