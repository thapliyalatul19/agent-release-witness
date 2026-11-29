# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Render a Report as terminal text, JSON, Markdown or self-contained HTML."""
from __future__ import annotations

import html
import json

from .audit import FAIL, PASS, Report

SECTIONS = (
    ("Used and never granted", ("UNGRANTED_CALL", "UNLISTED_CALL")),
    ("Used outside a declared limit", ("LIMIT_EXCEEDED",)),
    ("Limits that could not be checked", ("LIMIT_UNCHECKABLE",)),
    ("Granted and never used", ("UNUSED_GRANT",)),
    ("Offered by the server, not granted", ("EXPOSED_UNGRANTED",)),
    ("Grants that match no tool", ("STALE_GRANT",)),
    ("Recordings that are incomplete", ("CAPTURE_INCOMPLETE",)),
)


def _holds(report: Report) -> str:
    s = report.summary
    basis = "allowlist from the policy file" if report.has_allowlist else "no allowlist, so every offered tool counts"
    offered = "" if s["offered"] is None else f", server offers {s['offered']}"
    return f"{s['held']} tool(s){offered} ({basis})"


def _used(report: Report) -> str:
    s = report.summary
    return f"{s['used']} tool(s) in {s['calls']} call(s) across {s['logs']} log(s), {s['failed_calls']} failed"


def _limits(report: Report) -> str:
    """One line on limit coverage, or empty when every declared limit was checked."""
    s = report.summary
    bad = s.get("limit_checks_unchecked", 0)
    if not bad:
        return ""
    return f"{s.get('limit_checks', 0)} limit check(s) done, {bad} could not be done (not a pass)"


def _capture(report: Report) -> str:
    """One line on recording completeness, or empty when no source log is known to be incomplete."""
    names = sorted(report.incomplete)
    if not names:
        return ""
    return f"{len(names)} source log(s) incomplete ({', '.join(names)}): not a full record, so an unused tool may have been used"


def _counts(report: Report) -> str:
    s = report.summary
    return f"{s['high']} high, {s['medium']} medium, {s['low']} low"


def _sections(report: Report) -> list:
    out = []
    for title, codes in SECTIONS:
        found = [f for f in report.findings if f.code in codes]
        if found:
            out.append((title, found))
    return out


def _calls_cell(row) -> str:
    if not row.calls:
        return "0"
    return f"{row.calls} ({row.errors} failed)" if row.errors else str(row.calls)


# --- terminal ----------------------------------------------------------------


def to_text(report: Report, color: bool = False) -> str:
    def paint(text: str, code: str) -> str:
        return f"\x1b[{code}m{text}\x1b[0m" if color else text

    tone = {PASS: "32", FAIL: "31"}.get(report.verdict, "33")
    sev_tone = {"high": "31", "medium": "33", "low": "36"}
    out = [
        paint(f"GrantWitness: {report.agent}", "1"),
        f"  holds    {_holds(report)}",
        f"  used     {_used(report)}",
        f"  result   {paint(report.verdict, '1;' + tone)}  {_counts(report)}",
        f"  {report.headline}",
    ]
    if _limits(report):
        out.insert(3, f"  limits   {_limits(report)}")
    if _capture(report):
        out.insert(3, f"  capture  {_capture(report)}")
    for title, found in _sections(report):
        out += ["", f"  {title} ({len(found)})"]
        for f in found:
            tag = paint(f"[{f.severity.upper():<6}]", sev_tone[f.severity])
            gate = "" if f.gates else "  (does not fail the gate)"
            out.append(f"  {tag} {f.code}  {f.tool}{gate}")
            out.append(f"           {f.message}")
            out.extend(f"           {line}" for line in f.detail)
    if report.rows:
        width = max(len(r.tool.name) for r in report.rows)
        risk_w = max(len(r.tool.risk) for r in report.rows)
        out += ["", "  Every tool", f"    {'tool':<{width}}  {'risk':<{risk_w}}  {'calls':<12}  status"]
        for r in report.rows:
            out.append(f"    {r.tool.name:<{width}}  {r.tool.risk:<{risk_w}}  {_calls_cell(r):<12}  {r.status}")
    for warning in report.warnings:
        out += ["", f"  Note: {warning}"]
    return "\n".join(out) + "\n"


# --- JSON and Markdown -------------------------------------------------------


def to_json(report: Report) -> str:
    return json.dumps(report.to_dict(), indent=2, ensure_ascii=False) + "\n"


def _cell(text: str) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def to_markdown(report: Report) -> str:
    out = [
        f"## GrantWitness: {report.agent}",
        "",
        f"**{report.verdict}** ({_counts(report)}). {report.headline}",
        "",
        f"- Holds: {_holds(report)}",
        f"- Used: {_used(report)}",
    ]
    if _limits(report):
        out.append(f"- Limits: {_limits(report)}")
    if _capture(report):
        out.append(f"- Capture: {_capture(report)}")
    for title, found in _sections(report):
        out += ["", f"### {title} ({len(found)})", "", "| Severity | Code | Tool | What |", "| --- | --- | --- | --- |"]
        for f in found:
            what = " ".join([f.message] + f.detail)
            out.append(f"| {f.severity} | `{f.code}` | `{_cell(f.tool)}` | {_cell(what)} |")
    if report.rows:
        out += ["", "### Every tool", "", "| Tool | Risk | Calls | Status |", "| --- | --- | --- | --- |"]
        for r in report.rows:
            out.append(f"| `{_cell(r.tool.name)}` | {_cell(r.tool.label())} | {_calls_cell(r)} | {r.status} |")
    for warning in report.warnings:
        out += ["", f"> Note: {warning}"]
    return "\n".join(out) + "\n"


# --- HTML --------------------------------------------------------------------

_CSS = """
:root{--bg:#f6f7f9;--card:#fff;--ink:#16191d;--muted:#5d6672;--line:#dfe3e8;--ok:#177245;--ok-bg:#e3f4ea;
--bad:#b3261e;--bad-bg:#fbe9e7;--warn:#8a5a00;--warn-bg:#fdf1d7;--info:#1f5fa8;--info-bg:#e4eefb;--code:#f0f2f5}
@media (prefers-color-scheme:dark){:root{--bg:#101316;--card:#191d22;--ink:#e8ebee;--muted:#9aa4b0;--line:#2c333b;
--ok:#5fd08f;--ok-bg:#12301f;--bad:#ff8a80;--bad-bg:#3a1512;--warn:#f2c14e;--warn-bg:#3a2b05;--info:#8ab8f0;
--info-bg:#132740;--code:#22272e}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);
font:15px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
main{max-width:960px;margin:0 auto;padding:28px 16px 48px}
h1{font-size:15px;font-weight:600;color:var(--muted);margin:0 0 4px;letter-spacing:.02em}
h2{font-size:13px;text-transform:uppercase;letter-spacing:.08em;color:var(--muted);margin:32px 0 10px}
.spec{font-size:26px;font-weight:700;margin:0 0 14px;overflow-wrap:anywhere}
.verdict{display:inline-block;font-weight:700;font-size:14px;padding:5px 12px;border-radius:999px;letter-spacing:.04em}
.t-ok{color:var(--ok);background:var(--ok-bg)}.t-bad{color:var(--bad);background:var(--bad-bg)}
.t-warn{color:var(--warn);background:var(--warn-bg)}.t-info{color:var(--info);background:var(--info-bg)}
.headline{font-size:18px;margin:12px 0 0}
.trio{display:grid;grid-template-columns:repeat(3,1fr);gap:12px;margin-top:20px}
@media (max-width:640px){.trio{grid-template-columns:1fr}}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px}
.card small{display:block;color:var(--muted);font-size:12px;text-transform:uppercase;letter-spacing:.08em}
.card b{font-size:18px}.card span{display:block;color:var(--muted);font-size:13px;overflow-wrap:anywhere}
.find{background:var(--card);border:1px solid var(--line);border-left:4px solid var(--info);border-radius:8px;
padding:10px 14px;margin:8px 0}.find.high{border-left-color:var(--bad)}.find.medium{border-left-color:var(--warn)}
.find .name{font-weight:600;overflow-wrap:anywhere}
.tag{font-size:11px;color:var(--muted);border:1px solid var(--line);border-radius:4px;
padding:0 5px;margin-left:6px;vertical-align:1px}
.find p{margin:6px 0 0}
pre{margin:6px 0 0;background:var(--code);border-radius:6px;padding:8px 10px;font:12.5px/1.45 ui-monospace,Consolas,monospace;
white-space:pre-wrap;overflow-wrap:anywhere}
.scroll{overflow-x:auto;background:var(--card);border:1px solid var(--line);border-radius:10px}
table{border-collapse:collapse;width:100%;font-size:13px}
th,td{text-align:left;padding:7px 12px;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--muted);font-weight:600;font-size:12px}tr:last-child td{border-bottom:0}
td.mono{font:12.5px/1.45 ui-monospace,Consolas,monospace;overflow-wrap:anywhere}
.chip{font-size:11px;font-weight:600;padding:1px 7px;border-radius:999px;white-space:nowrap}
.note-line{margin:8px 0;padding:8px 12px;border-radius:6px;background:var(--warn-bg);color:var(--warn);font-size:14px}
footer{margin-top:36px;color:var(--muted);font-size:12px;overflow-wrap:anywhere}
"""

_SEV_TONE = {"high": "t-bad", "medium": "t-warn", "low": "t-info"}
_STATUS_TONE = {"used": "t-ok", "unused, accepted": "t-ok", "unused": "t-warn", "offered, not granted": "t-warn"}


def _code_spans(text: str) -> str:
    """Escape, then turn `name` into <code>name</code>."""
    parts = html.escape(text).split("`")
    out = []
    for i, part in enumerate(parts):
        out.append(f"<code>{part}</code>" if i % 2 and i < len(parts) - 1 else part)
    return "".join(out)


def to_html(report: Report) -> str:
    from . import __version__

    e = html.escape
    tone = {PASS: "t-ok", FAIL: "t-bad"}.get(report.verdict, "t-warn")
    s = report.summary
    offered = "No catalog" if s["offered"] is None else f"Server offers {s['offered']}"
    basis = "Allowlist from the policy file" if report.has_allowlist else "No allowlist: every offered tool counts"
    parts = [
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>",
        "<meta name='viewport' content='width=device-width,initial-scale=1'>",
        f"<title>GrantWitness: {e(report.verdict)} - {e(report.agent)}</title>",
        f"<style>{_CSS}</style></head><body><main>",
        "<h1>GrantWitness report</h1>",
        f"<p class='spec'>{e(report.agent)}</p>",
        f"<span class='verdict {tone}'>{e(report.verdict)}</span>",
        f"<p class='headline'>{e(report.headline)}</p>",
        "<div class='trio'>"
        f"<div class='card'><small>The agent holds</small><b>{s['held']} tool(s)</b>"
        f"<span>{e(offered)}. {e(basis)}.</span></div>"
        f"<div class='card'><small>The agent used</small><b>{s['used']} tool(s)</b>"
        f"<span>{s['calls']} call(s) across {s['logs']} log(s), {s['failed_calls']} failed</span></div>"
        f"<div class='card'><small>Findings</small><b>{len(report.findings)}</b><span>{e(_counts(report))}</span></div>"
        "</div>",
    ]
    if _limits(report):
        parts.append(f"<div class='note-line'><b>Limits:</b> {e(_limits(report))}</div>")
    if _capture(report):
        parts.append(f"<div class='note-line'><b>Capture:</b> {e(_capture(report))}</div>")
    for title, found in _sections(report):
        parts.append(f"<h2>{e(title)} ({len(found)})</h2>")
        for f in found:
            gate = "" if f.gates else "<span class='tag'>does not fail the gate</span>"
            parts.append(
                f"<div class='find {e(f.severity)}'><div class='name'>"
                f"<span class='chip {_SEV_TONE[f.severity]}'>{e(f.severity)}</span> {e(f.tool)}"
                f"<span class='tag'>{e(f.code)}</span>{gate}</div><p>{_code_spans(f.message)}</p>"
            )
            if f.detail:
                parts.append(f"<pre>{e(chr(10).join(f.detail))}</pre>")
            parts.append("</div>")
    if report.rows:
        parts.append(f"<h2>Every tool ({len(report.rows)})</h2>")
        parts.append(
            "<div class='scroll'><table><tr><th>Tool</th><th>Risk</th><th>Granted</th><th>Calls</th>"
            "<th>Last used</th><th>Status</th></tr>"
        )
        for r in report.rows:
            parts.append(
                f"<tr><td class='mono'>{e(r.tool.name)}</td>"
                f"<td><span class='chip {_SEV_TONE[r.tool.severity]}'>{e(r.tool.risk)}</span>"
                f"{' ' + e(r.tool.risk_note) if r.tool.risk_note else ''}</td>"
                f"<td>{'yes' if r.granted else 'no'}</td><td>{e(_calls_cell(r))}</td>"
                f"<td class='mono'>{e(r.last_ts)}</td>"
                f"<td><span class='chip {_STATUS_TONE.get(r.status, 't-bad')}'>{e(r.status)}</span></td></tr>"
            )
        parts.append("</table></div>")
    for warning in report.warnings:
        parts.append(f"<div class='note-line'><b>Note:</b> {e(warning)}</div>")
    parts.append(
        f"<footer>GrantWitness {e(__version__)} · {e(report.generated_at)} · tool list: {e(report.catalog_source)}"
        f"{' · strict' if report.strict else ''}</footer></main></body></html>"
    )
    return "\n".join(parts) + "\n"


FORMATS = {"json": to_json, "md": to_markdown, "html": to_html}
