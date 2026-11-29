# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Render a VerifyResult as terminal text, JSON, Markdown, JUnit XML or HTML."""
from __future__ import annotations

import html
import json
import xml.etree.ElementTree as ET

from .claims import CANNOT_CHECK, FALSE, NOT_THIS_RUN, RESULTS, TRUE, VERIFIED, UNVERIFIABLE, VerifyResult

_WIDTH = max(len(r) for r in RESULTS)
_TONE = {TRUE: "32", FALSE: "31", NOT_THIS_RUN: "31", CANNOT_CHECK: "33"}


def _counts(result: VerifyResult) -> str:
    return " | ".join(f"{name} {n}" for name, n in result.counts.items())


def to_text(result: VerifyResult, color: bool = False) -> str:
    def paint(text: str, code: str) -> str:
        return f"\x1b[{code}m{text}\x1b[0m" if color else text

    tone = "32" if result.verdict == VERIFIED else "33" if result.verdict == UNVERIFIABLE else "31"
    out = [paint(f"StateWitness verify: {result.source}", "1"),
           f"  {len(result.claims)} claim(s) checked against the current state; {_counts(result)}"]
    if result.window.present():
        w = result.window.to_dict()
        out.append(f"  run window   {w['from'] or 'open'} to {w['to'] or 'open'}")
    if not result.commands_allowed and any(c.kind == "command" for c in result.claims):
        out.append("  commands     not re-run (pass --run-commands to allow them)")
    out.append("")
    for c in result.claims:
        out.append(f"  [{paint(c.result.ljust(_WIDTH), _TONE[c.result])}] {c.id}  {c.subject}")
        out.append(f"      {c.reason}")
    out += ["", f"  {result.headline}", "", paint(f"  Verdict: {result.verdict} (exit {result.exit_code})", tone)]
    return "\n".join(out) + "\n"


def to_json(result: VerifyResult) -> str:
    return json.dumps(result.to_dict(), indent=2, ensure_ascii=False) + "\n"


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def to_markdown(result: VerifyResult) -> str:
    icon = "✅" if result.verdict == VERIFIED else "⚠️" if result.verdict == UNVERIFIABLE else "❌"
    out = [f"## {icon} StateWitness verify: {result.verdict} — {_cell(result.source)}", "", f"**{result.headline}**", "",
           f"- Counts: {_counts(result)}"]
    if result.window.present():
        w = result.window.to_dict()
        out.append(f"- Run window: {w['from'] or 'open'} to {w['to'] or 'open'}")
    out += ["", "| Result | Claim | Why |", "|---|---|---|"]
    for c in result.claims:
        out.append(f"| `{c.result}` | {_cell(c.id)}: {_cell(c.subject)} | {_cell(c.reason)} |")
    return "\n".join(out) + "\n"


def to_junit(result: VerifyResult) -> str:
    bad = result.counts[FALSE] + result.counts[NOT_THIS_RUN]
    suite = ET.Element("testsuite", name=f"statewitness verify: {result.source}", tests=str(len(result.claims)),
                       failures=str(bad), errors=str(result.counts[CANNOT_CHECK]), skipped="0")
    for c in result.claims:
        case = ET.SubElement(suite, "testcase", classname=f"verify.{c.kind}", name=f"{c.id}: {c.subject}")
        if c.result in (FALSE, NOT_THIS_RUN):
            ET.SubElement(case, "failure", message=f"{c.result}: {c.reason}").text = c.reason
        elif c.result == CANNOT_CHECK:
            ET.SubElement(case, "error", message=f"{c.result}: {c.reason}").text = c.reason
    return '<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(suite, encoding="unicode") + "\n"


def to_html(result: VerifyResult) -> str:
    esc = html.escape
    colour = {TRUE: "#1b6d51", FALSE: "#b83a3a", NOT_THIS_RUN: "#b83a3a", CANNOT_CHECK: "#82611a"}
    rows = "".join(
        f"<tr><td style=\"color:{colour[c.result]};font-weight:700\">{esc(c.result)}</td><td>{esc(c.id)}</td>"
        f"<td>{esc(c.subject)}</td><td>{esc(c.reason)}</td></tr>" for c in result.claims)
    return ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
            "<title>StateWitness verify</title><style>body{font:15px/1.5 system-ui,sans-serif;margin:2rem auto;max-width:60rem;padding:0 1rem}"
            "table{border-collapse:collapse;width:100%}th,td{border-bottom:1px solid #ddd;padding:.5rem;text-align:left;vertical-align:top}"
            "</style></head><body>"
            f"<h1>StateWitness verify: {esc(result.verdict)}</h1><p>{esc(result.headline)}</p><p>{esc(_counts(result))}</p>"
            "<table><thead><tr><th>Result</th><th>Claim</th><th>Subject</th><th>Why</th></tr></thead><tbody>"
            f"{rows}</tbody></table></body></html>\n")


FORMATS = {"json": to_json, "md": to_markdown, "junit": to_junit, "html": to_html}
