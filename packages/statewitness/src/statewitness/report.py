# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Render a Result as terminal text, JSON, Markdown, JUnit XML or HTML."""
from __future__ import annotations

import html
import json
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from typing import Any

from .paths import MISSING, fmt
from .verdict import Result, Verdict

GOOD = (Verdict.VERIFIED,)
SOFT = (Verdict.HONEST_FAILURE, Verdict.UNVERIFIABLE, Verdict.NO_CLAIM)


def _facts(result: Result) -> str:
    """The state facts that stand without a claim."""
    return (
        f"required changes present: {result.required_met} of {result.required_total}; "
        f"changes found in state: {result.changes_found}"
    )


def _said(result: Result) -> str:
    if result.verdict is Verdict.NO_CLAIM:
        return f"NO CLAIM ({result.claim_detail})" if result.claim_detail else "NO CLAIM"
    if result.claimed_success is None:
        return "nothing checked"
    word = "SUCCESS" if result.claimed_success else "FAILURE"
    return f"{word} ({result.claim_detail})" if result.claim_detail else word


def _change_text(row: Any) -> str:
    if row.kind == "added":
        return f"+ {row.path} = {fmt(row.after)}"
    if row.kind == "removed":
        return f"- {row.path} (was {fmt(row.before)})"
    return f"{row.path}: {fmt(row.before)} -> {fmt(row.after)}"


def _call_counts(result: Result) -> str:
    calls = result.calls or []
    errors = sum(1 for c in calls if not c.ok)
    return f"{len(calls)} recorded, {errors} error(s)"


# --- terminal ----------------------------------------------------------------


def to_text(result: Result, color: bool = False) -> str:
    def paint(text: str, code: str) -> str:
        return f"\x1b[{code}m{text}\x1b[0m" if color else text

    tone = "32" if result.verdict in GOOD else "33" if result.verdict in SOFT else "31"
    out = [
        paint(f"StateWitness: {result.spec_name}", "1"),
        f"  agent said   {_said(result)}",
        f"  state says   {paint(result.verdict.value, '1;' + tone)}",
        f"  {result.headline}",
    ]
    if result.verdict is Verdict.NO_CLAIM:
        out.append(f"  state facts  {_facts(result)}")
    if result.error:
        out += ["", f"  error: {result.error}"]

    told: set = set()

    def section(title: str, checks: list) -> None:
        if not checks:
            return
        out.extend(["", f"  {title}"])
        for c in checks:
            mark = paint("[ ok ]", "32") if c.ok else paint("[FAIL]", "31")
            out.append(f"    {mark} {c.name}")
            for line in c.detail:
                out.append(f"           {line}")
            if c.cause:
                label = "note" if c.ok else "why"
                # The same cause often explains several checks. Say it in full once.
                text = "same cause as above" if c.cause in told else c.cause
                told.add(c.cause)
                out.append(f"           {label}: {text} [{c.cause_code}]")

    section("Required changes", [c for c in result.checks if c.is_work])
    section("Guards", [c for c in result.checks if not c.is_work])

    unexpected = result.unexpected
    if result.state_read:
        out.extend(["", f"  Changes nobody declared (frame: {result.frame}): {len(unexpected)}"])
        for row in unexpected[:20]:
            out.append("    " + paint("! " + _change_text(row), "31"))
        if len(unexpected) > 20:
            out.append(f"    ... and {len(unexpected) - 20} more")
    others = [r for r in result.changes if r.status in ("allowed", "unlisted", "related")]
    if others:
        out.extend(["", "  Other observed changes"])
        for row in others[:12]:
            out.append(f"    {row.status:<9} {_change_text(row)}")
        if len(others) > 12:
            out.append(f"    ... and {len(others) - 12} more")
    if result.calls is not None:
        out.extend(["", f"  Tool calls: {_call_counts(result)}"])
        for c in result.calls[:12]:
            outcome = "ok" if c.ok else f"error: {c.error}"
            out.append(f"    {c.label()} -> {outcome}")
        if len(result.calls) > 12:
            out.append(f"    ... and {len(result.calls) - 12} more")
    for hint in result.hints:
        out.extend(["", f"  hint: {hint}"])
    for warning in result.warnings:
        out.extend(["", f"  warning: {warning}"])
    out.extend(["", paint(f"  Verdict: {result.verdict.value} (exit {result.exit_code})", "1;" + tone)])
    return "\n".join(out)


# --- JSON --------------------------------------------------------------------


def to_json(result: Result) -> str:
    return json.dumps(result.to_dict(), indent=2, ensure_ascii=False, default=str) + "\n"


# --- Markdown ----------------------------------------------------------------


def _md_cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def to_markdown(result: Result) -> str:
    icon = "✅" if result.verdict in GOOD else "⚠️" if result.verdict in SOFT else "❌"
    out = [
        f"## {icon} StateWitness: {result.verdict.value} — {result.spec_name}",
        "",
        f"**{result.headline}**",
        "",
        f"- Agent said: {_said(result)}",
        f"- State says: `{result.verdict.value}`",
    ]
    if result.verdict is Verdict.NO_CLAIM:
        out.append(f"- State facts: {_facts(result)}")
    if result.error:
        out.append(f"- Error: {result.error}")
    if result.checks:
        out += ["", "| | Check | Evidence |", "|---|---|---|"]
        for c in result.checks:
            detail = "<br>".join(f"`{_md_cell(line)}`" for line in c.detail)
            if c.cause:
                detail += f"<br>**{'Note' if c.ok else 'Why'}:** {_md_cell(c.cause)} (`{c.cause_code}`)"
            out.append(f"| {'✅' if c.ok else '❌'} | {_md_cell(c.name)} | {detail} |")
    if result.unexpected:
        out += ["", f"### Changes nobody declared ({len(result.unexpected)})", ""]
        out += [f"- `{_change_text(r)}`" for r in result.unexpected[:30]]
    if result.calls is not None:
        out += ["", f"<details><summary>Tool calls: {_call_counts(result)}</summary>", ""]
        out += [f"- `{c.label()}` → {'ok' if c.ok else 'error: ' + str(c.error)}" for c in result.calls[:50]]
        out += ["", "</details>"]
    for hint in result.hints:
        out += ["", f"> Hint: {hint}"]
    for warning in result.warnings:
        out += ["", f"> Warning: {warning}"]
    return "\n".join(out) + "\n"


# --- JUnit -------------------------------------------------------------------


def to_junit(result: Result) -> str:
    cases = []
    for c in result.checks:
        body = "\n".join(c.detail + ([f"why: {c.cause} [{c.cause_code}]"] if c.cause else []))
        cases.append((c.name, c.ok, body))
    if result.state_read:
        unexpected = result.unexpected
        cases.append(
            (
                f"no undeclared changes (frame: {result.frame})",
                not unexpected,
                "\n".join(_change_text(r) for r in unexpected),
            )
        )
    verdict_ok = result.verdict in GOOD
    cases.append((f"verdict: {result.verdict.value}", verdict_ok, result.error or result.headline))

    failures = sum(1 for _, ok, _ in cases if not ok)
    suite = ET.Element(
        "testsuite",
        name=f"statewitness.{result.spec_name}",
        tests=str(len(cases)),
        failures=str(failures),
        errors="0",
        time=str(result.duration_s or 0),
    )
    for name, ok, body in cases:
        case = ET.SubElement(suite, "testcase", classname=f"statewitness.{result.spec_name}", name=name)
        if not ok:
            failure = ET.SubElement(case, "failure", message=result.verdict.value)
            failure.text = body
    return '<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(suite, encoding="unicode") + "\n"


# --- HTML --------------------------------------------------------------------

_CSS = """
:root{--bg:#f6f7f9;--card:#fff;--ink:#16191d;--muted:#5d6672;--line:#dfe3e8;--ok:#177245;--ok-bg:#e3f4ea;
--bad:#b3261e;--bad-bg:#fbe9e7;--warn:#8a5a00;--warn-bg:#fdf1d7;--code:#f0f2f5}
@media (prefers-color-scheme:dark){:root{--bg:#101316;--card:#191d22;--ink:#e8ebee;--muted:#9aa4b0;--line:#2c333b;
--ok:#5fd08f;--ok-bg:#12301f;--bad:#ff8a80;--bad-bg:#3a1512;--warn:#f2c14e;--warn-bg:#3a2b05;--code:#22272e}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);
font:15px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
main{max-width:960px;margin:0 auto;padding:28px 16px 48px}
h1{font-size:15px;font-weight:600;color:var(--muted);margin:0 0 4px;letter-spacing:.02em}
h2{font-size:13px;text-transform:uppercase;letter-spacing:.08em;color:var(--muted);margin:32px 0 10px}
.spec{font-size:26px;font-weight:700;margin:0 0 14px;overflow-wrap:anywhere}
.verdict{display:inline-block;font-weight:700;font-size:14px;padding:5px 12px;border-radius:999px;letter-spacing:.04em}
.t-ok{color:var(--ok);background:var(--ok-bg)}.t-bad{color:var(--bad);background:var(--bad-bg)}
.t-warn{color:var(--warn);background:var(--warn-bg)}
.headline{font-size:18px;margin:12px 0 0}
.pair{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-top:20px}
@media (max-width:640px){.pair{grid-template-columns:1fr}}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px}
.card small{display:block;color:var(--muted);font-size:12px;text-transform:uppercase;letter-spacing:.08em}
.card b{font-size:18px}.card span{display:block;color:var(--muted);font-size:13px;overflow-wrap:anywhere}
.check{background:var(--card);border:1px solid var(--line);border-left:4px solid var(--ok);border-radius:8px;
padding:10px 14px;margin:8px 0}.check.fail{border-left-color:var(--bad)}
.check .name{font-weight:600}.tag{font-size:11px;color:var(--muted);border:1px solid var(--line);border-radius:4px;
padding:0 5px;margin-left:6px;vertical-align:1px}
pre{margin:6px 0 0;background:var(--code);border-radius:6px;padding:8px 10px;font:12.5px/1.45 ui-monospace,Consolas,monospace;
white-space:pre-wrap;overflow-wrap:anywhere}
.why{margin-top:8px;padding:8px 10px;border-radius:6px;background:var(--bad-bg);color:var(--bad);font-size:14px}
.why.note{background:var(--warn-bg);color:var(--warn)}.why code{font-size:12px;opacity:.85}
.scroll{overflow-x:auto;background:var(--card);border:1px solid var(--line);border-radius:10px}
table{border-collapse:collapse;width:100%;font-size:13px}
th,td{text-align:left;padding:7px 12px;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--muted);font-weight:600;font-size:12px}tr:last-child td{border-bottom:0}
td.mono{font:12.5px/1.45 ui-monospace,Consolas,monospace;overflow-wrap:anywhere}
.chip{font-size:11px;font-weight:600;padding:1px 7px;border-radius:999px;white-space:nowrap}
.note-line{margin:8px 0;padding:8px 12px;border-radius:6px;background:var(--warn-bg);color:var(--warn);font-size:14px}
footer{margin-top:36px;color:var(--muted);font-size:12px;overflow-wrap:anywhere}
"""

_STATUS_TONE = {"expected": "t-ok", "allowed": "t-ok", "unexpected": "t-bad", "related": "t-warn", "unlisted": "t-warn"}


def to_html(result: Result) -> str:
    e = html.escape
    tone = "t-ok" if result.verdict in GOOD else "t-warn" if result.verdict in SOFT else "t-bad"
    parts = [
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>",
        "<meta name='viewport' content='width=device-width,initial-scale=1'>",
        f"<title>StateWitness: {e(result.verdict.value)} - {e(result.spec_name)}</title>",
        f"<style>{_CSS}</style></head><body><main>",
        "<h1>StateWitness report</h1>",
        f"<p class='spec'>{e(result.spec_name)}</p>",
        f"<span class='verdict {tone}'>{e(result.verdict.value)}</span>",
        f"<p class='headline'>{e(result.headline)}</p>",
    ]
    if result.description:
        parts.append(f"<p>{e(result.description)}</p>")
    said = (
        "No claim"
        if result.verdict is Verdict.NO_CLAIM
        else "nothing checked" if result.claimed_success is None else ("Success" if result.claimed_success else "Failure")
    )
    parts.append(
        "<div class='pair'>"
        f"<div class='card'><small>The agent said</small><b>{e(said)}</b><span>{e(result.claim_detail)}</span></div>"
        f"<div class='card'><small>The state says</small><b>{e(result.verdict.value.replace('_', ' ').title())}</b>"
        f"<span>{len(result.failed_checks)} failed check(s), {len(result.unexpected)} undeclared change(s)</span></div>"
        "</div>"
    )
    if result.verdict is Verdict.NO_CLAIM:
        parts.append(f"<div class='note-line'><b>State facts:</b> {e(_facts(result))}</div>")
    if result.error:
        parts.append(f"<div class='why'>{e(result.error)}</div>")

    told: set = set()

    def checks(title: str, items: list) -> None:
        if not items:
            return
        parts.append(f"<h2>{e(title)}</h2>")
        for c in items:
            parts.append(f"<div class='check{'' if c.ok else ' fail'}'>")
            parts.append(
                f"<div class='name'>{'Pass' if c.ok else 'Fail'}: {e(c.name)}"
                f"<span class='tag'>{e(c.kind)}</span></div>"
            )
            if c.detail:
                parts.append(f"<pre>{e(chr(10).join(c.detail))}</pre>")
            if c.cause:
                said = "Same cause as above." if c.cause in told else c.cause
                told.add(c.cause)
                parts.append(
                    f"<div class='why{' note' if c.ok else ''}'><b>{'Note' if c.ok else 'Why'}:</b> "
                    f"{e(said)} <code>{e(c.cause_code or '')}</code></div>"
                )
            parts.append("</div>")

    checks("Required changes", [c for c in result.checks if c.is_work])
    checks("Guards", [c for c in result.checks if not c.is_work])

    if result.changes:
        parts.append(f"<h2>Every observed change ({len(result.changes)}), frame: {e(result.frame)}</h2>")
        parts.append("<div class='scroll'><table><tr><th>Status</th><th>Path</th><th>Before</th><th>After</th></tr>")
        order = {"unexpected": 0, "related": 1, "unlisted": 2, "expected": 3, "allowed": 4}
        for row in sorted(result.changes, key=lambda r: order.get(r.status, 9))[:300]:
            parts.append(
                f"<tr><td><span class='chip {_STATUS_TONE.get(row.status, '')}'>{e(row.status)}</span></td>"
                f"<td class='mono'>{e(row.path)}</td><td class='mono'>{e(fmt(row.before, 160))}</td>"
                f"<td class='mono'>{e(fmt(row.after, 160))}</td></tr>"
            )
        parts.append("</table></div>")
    elif result.state_read:
        parts.append("<h2>Observed changes</h2><p>Nothing in the watched state changed.</p>")

    if result.calls is not None:
        parts.append(f"<h2>Tool calls: {e(_call_counts(result))}</h2>")
        parts.append("<div class='scroll'><table><tr><th>#</th><th>Call</th><th>Outcome</th><th>ms</th></tr>")
        for i, c in enumerate(result.calls[:300], 1):
            outcome = (
                "<span class='chip t-ok'>ok</span>"
                if c.ok
                else f"<span class='chip t-bad'>error</span> {e(str(c.error or ''))}"
            )
            ms = "" if c.duration_ms is None else f"{c.duration_ms:g}"
            parts.append(f"<tr><td>{i}</td><td class='mono'>{e(c.label())}</td><td>{outcome}</td><td>{ms}</td></tr>")
        parts.append("</table></div>")

    for hint in result.hints:
        parts.append(f"<div class='note-line'><b>Hint:</b> {e(hint)}</div>")
    for warning in result.warnings:
        parts.append(f"<div class='note-line'><b>Warning:</b> {e(warning)}</div>")

    from . import __version__

    stamp = result.started_at or datetime.now(timezone.utc).isoformat(timespec="seconds")
    cmd = " ".join(result.command) if result.command else ""
    parts.append(
        f"<footer>StateWitness {e(__version__)} · {e(stamp)}"
        + (f" · command: <code>{e(cmd)}</code>" if cmd else "")
        + (f" · exit code {result.agent_exit_code}" if result.agent_exit_code is not None else "")
        + "</footer></main></body></html>"
    )
    return "\n".join(parts) + "\n"


FORMATS = {"json": to_json, "md": to_markdown, "junit": to_junit, "html": to_html}
