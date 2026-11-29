# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Reports: terminal text, JSON, Markdown, JUnit XML and one HTML page."""

from __future__ import annotations

import html
import json
import xml.etree.ElementTree as ET
from typing import List

from . import __version__
from .gate import BLOCKED, INCOMPLETE, PASS, SKIPPED, CheckResult, Decision
from .readers import LABELS

_COLORS = {PASS: "32", BLOCKED: "31", INCOMPLETE: "33", SKIPPED: "2"}


def _kinds(result: CheckResult) -> str:
    kinds = sorted({LABELS[e.kind] for e in result.files})
    if kinds:
        return ", ".join(kinds)
    return LABELS[result.check.kind] if result.check.kind else "-"


def _waiver_line(use) -> str:
    w = use.waiver
    target = f"{w.check} / {w.code}" + ("" if w.subject == "*" else f" / {w.subject}")
    if use.state == "active":
        left = "expires today" if use.days_left == 0 else f"{use.days_left} day{'s' if use.days_left != 1 else ''} left"
        return f"{target}: active until {w.expires.isoformat()} ({left}), used {use.used} time{'s' if use.used != 1 else ''}. Owner {w.owner}. Reason: {w.reason}"
    if use.state == "expired":
        return f"{target}: EXPIRED on {w.expires.isoformat()}. Owner {w.owner}. It waives nothing."
    if use.state == "too-long":
        return f"{target}: IGNORED. It runs to {w.expires.isoformat()}, past the policy's waiver length limit. Owner {w.owner}."
    return f"{target}: matched no finding. Remove it. Owner {w.owner}, expires {w.expires.isoformat()}."


# ----------------------------------------------------------------------- text


def to_text(decision: Decision, color: bool = False) -> str:
    def paint(text: str, status: str) -> str:
        return f"\033[{_COLORS[status]}m{text}\033[0m" if color else text

    lines: List[str] = []
    name = f" for {decision.release}" if decision.release else ""
    lines.append(f"GateWitness{name}: {paint(decision.verdict, decision.verdict)}")
    lines.append(decision.headline)
    lines.append("")
    width = max([len(r.check.id) for r in decision.checks] + [5])
    lines.append(f"  {'check'.ljust(width)}  status      files  block  waived  noted  evidence")
    lines.append(f"  {'-' * width}  ----------  -----  -----  ------  -----  --------")
    for r in decision.checks:
        noted = len([j for j in r.findings if j.state == "noted"])
        lines.append(
            f"  {r.check.id.ljust(width)}  {paint(r.status.ljust(10), r.status)}  {len(r.files):5d}  "
            f"{len(r.blocking):5d}  {len(r.waived):6d}  {noted:5d}  {_kinds(r)}"
        )
    for r in decision.checks:
        if not (r.blocking or r.gaps or r.waived):
            continue
        lines.append("")
        lines.append(f"{r.check.id}: {r.status}")
        for gap in r.gaps:
            where = f" [{gap.file}]" if gap.file else ""
            lines.append(f"  no evidence  {gap.code}{where}: {gap.message}")
        for j in r.blocking:
            lines.append(f"  blocks       {j.finding.code} ({j.severity}) [{j.file}]: {j.finding.message}")
            if j.note:
                lines.append(f"               {j.note}")
        for j in r.waived:
            lines.append(f"  waived       {j.finding.code} ({j.severity}) [{j.file}]: {j.finding.message}")
            lines.append(f"               Waived by {j.waiver.owner} until {j.waiver.expires.isoformat()}: {j.waiver.reason}")
    if decision.waivers:
        lines.append("")
        lines.append("Waivers")
        for use in decision.waivers:
            lines.append(f"  {_waiver_line(use)}")
        soon = [u for u in decision.waivers if u.state == "active" and u.days_left <= 7]
        if soon:
            lines.append(f"  {len(soon)} active waiver{'s' if len(soon) != 1 else ''} expire{'s' if len(soon) == 1 else ''} within 7 days.")
    lines.append("")
    lines.append(f"Exit code {decision.exit_code}.")
    return "\n".join(lines) + "\n"


# ----------------------------------------------------------------------- JSON


def to_dict(decision: Decision) -> dict:
    """The result file. It follows the same contract GateWitness reads as a
    ``witness-result``, so one gate's result can be evidence for another."""
    findings = []
    checks = []
    for r in decision.checks:
        for gap in r.gaps:
            findings.append({"code": gap.code, "severity": "high", "check": r.check.id, "subject": gap.file, "message": gap.message, "state": "no-evidence"})
        for j in r.findings:
            item = {
                "code": j.finding.code,
                "severity": j.severity,
                "check": r.check.id,
                "subject": j.finding.subject,
                "message": j.finding.message,
                "state": j.state,
                "file": j.file,
            }
            if j.waiver is not None:
                item["waiver"] = {"owner": j.waiver.owner, "reason": j.waiver.reason, "expires": j.waiver.expires.isoformat(), "applied": j.state == "waived"}
            findings.append(item)
        checks.append(
            {
                "id": r.check.id,
                "status": r.status,
                "required": r.check.required,
                "kind": r.check.kind,
                "fail_on": r.check.fail_on,
                "patterns": r.check.files,
                "blocking": len(r.blocking),
                "waived": len(r.waived),
                "gaps": [g.code for g in r.gaps],
                "files": [
                    {
                        "path": e.path,
                        "kind": e.kind,
                        "verdict": e.verdict,
                        "summary": e.summary,
                        "sha256": e.sha256,
                        "generated_at": e.generated_at.isoformat() if e.generated_at else None,
                    }
                    for e in r.files
                ],
            }
        )
    return {
        "schema_version": 1,
        "tool": "gatewitness",
        "version": __version__,
        "generated_at": decision.generated_at.isoformat(timespec="seconds"),
        "release": decision.release,
        "verdict": decision.verdict,
        "exit_code": decision.exit_code,
        "headline": decision.headline,
        "policy": {"sha256": decision.policy.sha256, "max_waiver_days": decision.policy.max_waiver_days},
        "checks": checks,
        "findings": findings,
        "waivers": [
            {
                "check": u.waiver.check,
                "code": u.waiver.code,
                "subject": u.waiver.subject,
                "owner": u.waiver.owner,
                "reason": u.waiver.reason,
                "expires": u.waiver.expires.isoformat(),
                "state": u.state,
                "used": u.used,
            }
            for u in decision.waivers
        ],
    }


def to_json(decision: Decision) -> str:
    return json.dumps(to_dict(decision), indent=2, ensure_ascii=False) + "\n"


# ------------------------------------------------------------------- Markdown


def _cell(text: str) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def to_markdown(decision: Decision) -> str:
    mark = {PASS: "✅", BLOCKED: "❌", INCOMPLETE: "⚠️", SKIPPED: "➖"}
    name = f" for {decision.release}" if decision.release else ""
    lines = [f"## {mark[decision.verdict]} GateWitness{name}: {decision.verdict}", "", decision.headline, ""]
    lines += ["| Check | Status | Files | Blocking | Waived | Evidence |", "|---|---|---:|---:|---:|---|"]
    for r in decision.checks:
        lines.append(f"| {_cell(r.check.id)} | {mark[r.status]} {r.status} | {len(r.files)} | {len(r.blocking)} | {len(r.waived)} | {_cell(_kinds(r))} |")
    rows = []
    for r in decision.checks:
        for gap in r.gaps:
            rows.append(f"| {_cell(r.check.id)} | no evidence | {gap.code} | {_cell(gap.file)} | {_cell(gap.message)} |")
        for j in r.blocking:
            rows.append(f"| {_cell(r.check.id)} | blocks | {_cell(j.finding.code)} ({j.severity}) | {_cell(j.file)} | {_cell(j.finding.message + (' ' + j.note if j.note else ''))} |")
        for j in r.waived:
            rows.append(f"| {_cell(r.check.id)} | waived | {_cell(j.finding.code)} ({j.severity}) | {_cell(j.file)} | {_cell(j.finding.message)} Waived by {_cell(j.waiver.owner)} until {j.waiver.expires.isoformat()}. |")
    if rows:
        lines += ["", "| Check | Ruling | Code | File | What |", "|---|---|---|---|---|"] + rows
    if decision.waivers:
        lines += ["", "**Waivers**", ""] + [f"- {_waiver_line(u)}" for u in decision.waivers]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------- JUnit


def to_junit(decision: Decision) -> str:
    suite = ET.Element("testsuite", name="gatewitness" + (f" {decision.release}" if decision.release else ""))
    failures = errors = skipped = 0
    for r in decision.checks:
        case = ET.SubElement(suite, "testcase", classname="gatewitness", name=r.check.id)
        if r.status == BLOCKED:
            failures += 1
            node = ET.SubElement(case, "failure", message=f"{len(r.blocking)} blocking finding{'s' if len(r.blocking) != 1 else ''}")
            node.text = "\n".join(f"{j.finding.code} ({j.severity}) [{j.file}]: {j.finding.message}" for j in r.blocking)
        elif r.status == INCOMPLETE:
            errors += 1
            node = ET.SubElement(case, "error", message="no usable evidence")
            node.text = "\n".join(f"{g.code} [{g.file}]: {g.message}" for g in r.gaps)
        elif r.status == SKIPPED:
            skipped += 1
            ET.SubElement(case, "skipped", message="optional check, no file found")
    suite.set("tests", str(len(decision.checks)))
    suite.set("failures", str(failures))
    suite.set("errors", str(errors))
    suite.set("skipped", str(skipped))
    suite.set("timestamp", decision.generated_at.isoformat(timespec="seconds"))
    return '<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(suite, encoding="unicode") + "\n"


# ----------------------------------------------------------------------- HTML

_CSS = """
:root{--bg:#f6f7f9;--card:#fff;--ink:#1c2330;--dim:#5b6676;--line:#dfe3ea;--pass:#17713a;--passbg:#e3f4e9;
--block:#b3261e;--blockbg:#fbe6e4;--inc:#8a5a00;--incbg:#fdf1d6;--skip:#5b6676;--skipbg:#eceff3}
@media (prefers-color-scheme:dark){:root{--bg:#12161c;--card:#1b212b;--ink:#e6eaf0;--dim:#9aa5b5;--line:#2c3542;
--pass:#6fd08f;--passbg:#163324;--block:#ff8f86;--blockbg:#3d1b19;--inc:#f2c35b;--incbg:#3a2d10;--skip:#9aa5b5;--skipbg:#252d39}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:980px;margin:0 auto;padding:28px 16px 48px}
h1{font-size:22px;margin:0 0 4px}h2{font-size:16px;margin:28px 0 10px}
.sub{color:var(--dim);margin:0 0 18px}
.verdict{border-radius:10px;padding:18px 20px;margin-bottom:22px;border:1px solid var(--line)}
.verdict b{font-size:26px;letter-spacing:.02em;display:block}
.PASS{background:var(--passbg);color:var(--pass)}.BLOCKED{background:var(--blockbg);color:var(--block)}
.INCOMPLETE{background:var(--incbg);color:var(--inc)}.SKIPPED{background:var(--skipbg);color:var(--skip)}
.verdict span{color:var(--ink)}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px;margin-bottom:12px}
.card h3{margin:0 0 6px;font-size:15px;display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.pill{font-size:12px;font-weight:600;border-radius:999px;padding:2px 10px}
.meta{color:var(--dim);font-size:13px;margin:0 0 8px}
table{border-collapse:collapse;width:100%;font-size:14px}th,td{text-align:left;padding:6px 8px;border-top:1px solid var(--line);vertical-align:top}
th{color:var(--dim);font-weight:600;border-top:0}
.wrap{overflow-x:auto}code{font:13px ui-monospace,Consolas,monospace;word-break:break-all}
.tag{font-weight:600;white-space:nowrap}.t-blocks{color:var(--block)}.t-waived{color:var(--inc)}.t-gap{color:var(--inc)}.t-noted{color:var(--dim)}
footer{color:var(--dim);font-size:12px;margin-top:28px}
"""


def to_html(decision: Decision) -> str:
    e = html.escape
    out = ["<!doctype html>", '<html lang="en"><head><meta charset="utf-8">', '<meta name="viewport" content="width=device-width,initial-scale=1">']
    out.append(f"<title>GateWitness: {e(decision.verdict)}</title><style>{_CSS}</style></head><body><main>")
    out.append("<h1>GateWitness release decision</h1>")
    release = e(decision.release) if decision.release else "unnamed release"
    out.append(f'<p class="sub">{release} · decided {e(decision.generated_at.strftime("%Y-%m-%d %H:%M UTC"))}</p>')
    out.append(f'<div class="verdict {decision.verdict}"><b>{decision.verdict}</b><span>{e(decision.headline)}</span></div>')
    out.append("<h2>Checks</h2>")
    for r in decision.checks:
        out.append('<div class="card">')
        need = "required" if r.check.required else "optional"
        out.append(f'<h3>{e(r.check.id)} <span class="pill {r.status}">{r.status}</span></h3>')
        out.append(f'<p class="meta">{need} · blocks on {e(r.check.fail_on)} and above · looks for <code>{e(", ".join(r.check.files))}</code></p>')
        if r.files:
            out.append('<div class="wrap"><table><tr><th>File</th><th>Written by</th><th>Its verdict</th><th>Summary</th><th>SHA-256</th></tr>')
            for f in r.files:
                out.append(f"<tr><td><code>{e(f.path)}</code></td><td>{e(LABELS[f.kind])}</td><td>{e(f.verdict)}</td><td>{e(f.summary)}</td><td><code>{f.sha256[:12]}</code></td></tr>")
            out.append("</table></div>")
        rows = []
        for gap in r.gaps:
            rows.append(f'<tr><td class="tag t-gap">no evidence</td><td>{e(gap.code)}</td><td><code>{e(gap.file)}</code></td><td>{e(gap.message)}</td></tr>')
        for j in r.findings:
            text = e(j.finding.message)
            if j.state == "waived":
                text += f"<br><em>Waived by {e(j.waiver.owner)} until {j.waiver.expires.isoformat()}: {e(j.waiver.reason)}</em>"
            if j.note:
                text += f"<br><em>{e(j.note)}</em>"
            rows.append(f'<tr><td class="tag t-{j.state}">{j.state}</td><td>{e(j.finding.code)} ({j.severity})</td><td><code>{e(j.file)}</code></td><td>{text}</td></tr>')
        if rows:
            out.append('<div class="wrap"><table><tr><th>Ruling</th><th>Code</th><th>File</th><th>What</th></tr>' + "".join(rows) + "</table></div>")
        out.append("</div>")
    if decision.waivers:
        out.append("<h2>Waivers</h2><div class=\"card\"><table>")
        for use in decision.waivers:
            out.append(f"<tr><td>{e(_waiver_line(use))}</td></tr>")
        out.append("</table></div>")
    out.append(f'<footer>GateWitness {__version__} · policy SHA-256 <code>{decision.policy.sha256[:12]}</code> · A PASS means the named evidence met this policy. It is not a statement that the release is safe.</footer>')
    out.append("</main></body></html>")
    return "\n".join(out) + "\n"
