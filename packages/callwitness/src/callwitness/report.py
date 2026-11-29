# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Render a portable HTML report from the public CallWitness evidence format."""

from base64 import b64encode
from hashlib import sha256
from html import escape


_STATUS = {
    "regression": ("Regression", "Regressions"),
    "retained": ("Retained", "Retained"),
    "baseline_invalid": ("Baseline invalid", "Baseline invalid"),
    "recovered": ("Recovered", "Recovered"),
}

_CSS = """
:root {
  color-scheme: light;
  --ink: #152827; --muted: #495b59; --line: #d7dfdc; --paper: #fcfdf9;
  --teal: #08604f; --red: #922e22; --amber: #735017;
  --sans: 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', Arial, sans-serif;
  --mono: 'IBM Plex Mono', ui-monospace, 'Cascadia Code', Consolas, monospace;
}
* { box-sizing: border-box; }
html { scroll-padding: 24px; }
body { margin: 0; background: var(--paper); color: var(--ink); font: 15px/1.5 var(--sans); }
a { color: var(--teal); text-underline-offset: .2em; }
a:focus-visible, button:focus-visible, summary:focus-visible { outline: 3px solid #0069a4; outline-offset: 3px; }
.wrap { max-width: 1192px; margin: auto; padding: 0 40px; }
.mast { border-bottom: 1px solid var(--line); }
.mast .wrap { min-height: 65px; display: flex; align-items: center; justify-content: space-between; gap: 14px; }
.brand { display: inline-flex; align-items: center; gap: 10px; font-weight: 700; font-size: 19px; letter-spacing: -.04em; }
.mark { width: 26px; height: 26px; border-radius: 6px; background: #163e37;
        display: inline-flex; align-items: center; justify-content: center; gap: 2px; }
.mark i { width: 3px; height: 7px; border-radius: 2px; background: #d4efbc; }
.mark i:nth-child(2) { height: 14px; }
.mark i:nth-child(3) { height: 10px; }
nav { display: flex; gap: 22px; }
nav a { color: var(--muted); font-size: 14px; font-weight: 600; text-decoration: none; }
nav a:hover { text-decoration: underline; }
.overview { padding-top: 42px; }
.hero { color: #f4faf3; background: #183b35; border-radius: 15px; padding: 30px 34px 34px; }
.kicker { color: #c9dfd0; font: 600 11px/1.3 var(--mono); text-transform: uppercase; letter-spacing: .11em; }
h1 { margin: 12px 0 8px; font-size: clamp(31px, 4.2vw, 52px); letter-spacing: -.055em; line-height: 1.08; }
.hero p { margin: 0; color: #dce9df; font-size: 16px; }
.metrics { display: grid; grid-template-columns: repeat(4, 1fr); gap: 0; padding: 24px 0;
           border-bottom: 1px solid var(--line); margin: 0; }
.metrics > div { padding: 0 20px; border-left: 1px solid var(--line); display: flex; flex-direction: column-reverse; gap: 1px; }
.metrics > div:first-child { border: 0; padding-left: 0; }
.metrics dt { color: var(--muted); font-size: 13px; }
.metrics dd { margin: 0; font: 600 28px/1.2 var(--sans); letter-spacing: -.055em; font-variant-numeric: tabular-nums; }
.evidence, .catalog { margin-top: 38px; }
h2 { font-size: 25px; line-height: 1.2; letter-spacing: -.045em; margin: 0; }
.intro { margin: 6px 0 16px; color: var(--muted); }
.filters { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; margin: 0 0 14px; }
[hidden] { display: none !important; }
.filters button { border: 1px solid var(--line); border-radius: 6px; background: white; color: var(--ink);
                  font: 600 13px/1.5 var(--sans); padding: 4px 10px; cursor: pointer; }
.filters button:hover { border-color: var(--teal); }
.filters button[aria-pressed=true] { color: #fff; background: #23453d; border-color: #23453d; }
.frame { border: 1px solid var(--line); border-radius: 10px; overflow: hidden; }
table { width: 100%; border-collapse: collapse; table-layout: fixed; text-align: left; font-size: 14px; }
thead { color: var(--muted); background: #edf2ee; }
thead th { font-size: 12px; font-weight: 650; }
th, td { padding: 12px 14px; vertical-align: top; overflow-wrap: anywhere; }
thead th:nth-child(1) { width: 24%; } thead th:nth-child(2) { width: 17%; }
thead th:nth-child(3) { width: 19%; } thead th:nth-child(4) { width: 26%; }
tbody th { font-weight: 600; }
tbody tr { border-top: 1px solid var(--line); background: #fff; }
tbody tr[data-status=regression] { background: #fdf7f4; }
tbody tr[data-status=regression] th { box-shadow: inset 3px 0 #bb4b39; }
code { font: .88em/1.45 var(--mono); overflow-wrap: anywhere; }
.tool { display: block; font-size: 12px; color: var(--muted); font-weight: 400; margin-top: 3px; }
.badge { display: inline-block; border-radius: 4px; padding: 2px 7px; font-size: 12px; white-space: normal; font-weight: 650; }
.regression { background: #fae0d8; color: var(--red); }
.retained, .recovered { background: #dcefe4; color: #195641; }
.baseline_invalid { background: #faebcd; color: var(--amber); }
.result { font-weight: 650; font-size: 13px; }
.pass { color: var(--teal); } .fail { color: var(--red); }
.issue { display: block; margin-top: 4px; color: var(--muted); font-size: 12px; }
.issue code { color: var(--ink); font-size: 11px; }
.issue span { display: block; }
details { font-size: 12px; margin-top: 4px; }
summary { cursor: pointer; color: var(--teal); }
.catalog { padding-bottom: 38px; }
.catalog-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; margin-top: 15px; }
.catalog-card { border: 1px solid var(--line); border-radius: 8px; background: white; padding: 15px 18px; }
.catalog-card h3 { font-size: 14px; margin: 0 0 6px; }
.tokens { margin: 0; padding: 0; display: flex; gap: 4px; flex-wrap: wrap; list-style: none; }
.tokens li { max-width: 100%; overflow-wrap: anywhere; background: #f0f4ef; border-radius: 3px; padding: 2px 6px; }
.none { margin: 0; color: var(--muted); font-size: 13px; }
footer { border-top: 1px solid var(--line); padding: 16px 0 24px; color: var(--muted); font-size: 12px; }
.sr-only { position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px; overflow: hidden; clip-path: inset(50%); white-space: nowrap; border: 0; }
@media (max-width: 800px) {
  .wrap { padding: 0 20px; } .overview { padding-top: 22px; } .hero { padding: 22px; }
  .metrics > div { padding: 0 10px; } th, td { padding: 10px 8px; }
}
@media (max-width: 620px) {
  .wrap { padding: 0 16px; } .mast .wrap { min-height: 55px; }
  .brand { font-size: 16px; } nav { gap: 12px; } nav a { font-size: 12px; }
  .overview { padding-top: 18px; } .hero { padding: 22px 19px; }
  .hero p { font-size: 14px; } .metrics { grid-template-columns: 1fr 1fr; padding: 15px 0; row-gap: 13px; }
  .metrics > div:nth-child(3) { border: 0; padding-left: 0; } .metrics dd { font-size: 23px; }
  .evidence, .catalog { margin-top: 26px; } .catalog-grid { grid-template-columns: 1fr; }
  .frame { border: 0; overflow: visible; } table, tbody { display: block; }
  thead { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
  tbody tr { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); padding: 12px; margin: 0 0 10px;
             gap: 9px 12px; border: 1px solid var(--line); border-radius: 8px; }
  tbody tr[data-status=regression] { border-left: 3px solid #bb4b39; }
  tbody tr[data-status=regression] th { box-shadow: none; }
  tbody th, tbody td { padding: 0; text-align: left; }
  td::before { content: attr(data-label); display: block; color: var(--muted); font-size: 11px; font-weight: 600; }
  tbody td:last-child { grid-column: 1 / -1; }
  tbody td:last-child::before { display: none; }
}
@media print {
  html { color-scheme: light; } body { background: white; font-size: 11pt; }
  .wrap { max-width: none; padding: 0; } .filters, nav, .mark { display: none; }
  .overview { padding-top: 15px; } .hero { background: white; color: black; border: 1px solid #777; padding: 14px; }
  .hero p, .kicker { color: #444; } .evidence, .catalog { margin-top: 16px; }
  tr, .catalog-card { break-inside: avoid; } .frame { overflow: visible; } thead { display: table-header-group; }
}
"""

_SCRIPT = """
const controls = document.querySelector('.filters');
const rows = [...document.querySelectorAll('tbody tr[data-status]')];
controls.addEventListener('click', event => {
  const selected = event.target.closest('button[data-filter]');
  if (!selected) return;
  for (const button of controls.querySelectorAll('button')) {
    button.setAttribute('aria-pressed', String(button === selected));
  }
  const status = selected.dataset.filter;
  for (const row of rows) row.hidden = status !== 'all' && row.dataset.status !== status;
  const visible = rows.filter(row => !row.hidden).length;
  document.getElementById('count').textContent = visible + ' of ' + rows.length + ' calls shown';
});
controls.hidden = false;
"""


def _text(value):
    return escape(str(value), quote=True)


def _quantity(count, singular, plural=None):
    word = singular if count == 1 else (plural or singular + "s")
    return f"{count} {word}"


def _issue(issue):
    path = _text(issue["path"]) or "(root)"
    return (
        f'<div class="issue"><code>{path}</code> · <code>{_text(issue["keyword"])}</code>'
        f' <span>{_text(issue["message"])}</span></div>'
    )


def _validation(issues):
    if not issues:
        return '<span class="result pass">Accepted</span>'
    result = '<span class="result fail">Rejected</span>' + _issue(issues[0])
    if len(issues) > 1:
        rest = "".join(_issue(issue) for issue in issues[1:])
        result += f'<details><summary>{len(issues) - 1} more</summary>{rest}</details>'
    return result


def _row(call):
    status = call["status"]
    return (
        f'<tr data-status="{_text(status)}"><th scope="row"><code>{_text(call["id"])}</code>'
        f' <code class="tool">{_text(call["tool"])}</code></th>'
        f'<td data-label="Workflow">{_text(call["workflow"])}</td>'
        f'<td data-label="Baseline">{_validation(call["before"])}</td>'
        f'<td data-label="Candidate">{_validation(call["after"])}</td>'
        f'<td data-label="Impact"><span class="badge {_text(status)}">{_STATUS[status][0]}</span></td></tr>'
    )


def _card(heading, tools):
    if tools:
        entries = "".join(f"<li><code>{_text(tool)}</code></li>" for tool in tools)
        body = f'<ul class="tokens">{entries}</ul>'
    else:
        body = '<p class="none">None</p>'
    return f'<div class="catalog-card"><h3>{heading}</h3>{body}</div>'


def render_html(report: dict) -> str:
    """Return a single offline report. Data enters the HTML through escaped text only."""
    counts = report["summary"]
    calls = report["calls"]
    regressions = counts["regression"]
    affected = len({call["workflow"] for call in calls if call["status"] == "regression"})
    coverage = report["coverage"]
    observed = set(coverage["observed_tools"]) & set(coverage["candidate_tools"])
    if regressions:
        verb = "regresses" if regressions == 1 else "regress"
        headline = f'{_quantity(regressions, "recorded call")} {verb}'
        description = (
            f'The candidate rejects previously accepted inputs from {_quantity(affected, "workflow")}.'
        )
    elif not counts["retained"]:
        headline = "No baseline-valid calls"
        description = "This corpus contains no previously accepted inputs to check for regression."
    else:
        headline = "No recorded calls regress"
        description = f'The candidate still accepts all {_quantity(counts["retained"], "baseline-valid call")}.'
    metrics = [
        ("Recorded calls", counts["total"]), ("Affected workflows", affected),
        ("Retained calls", counts["retained"]),
        ("Candidate tools observed", f'{len(observed)} / {len(coverage["candidate_tools"])}'),
    ]
    metric_html = "".join(f'<div><dt>{label}</dt><dd>{_text(value)}</dd></div>' for label, value in metrics)
    filters = ['<button type="button" data-filter="all" aria-pressed="true">All calls</button>']
    for status, (_, label) in _STATUS.items():
        if counts[status]:
            filters.append(
                f'<button type="button" data-filter="{status}" aria-pressed="false">'
                f'{label} ({_text(counts[status])})</button>'
            )
    # Put newly broken calls first. Preserve the corpus order within a status.
    order = ("regression", "baseline_invalid", "recovered", "retained")
    rows = "".join(_row(call) for call in sorted(calls, key=lambda item: order.index(item["status"])))
    catalog = report["catalog"]
    cards = "".join([
        _card("Input schema changed", catalog["changed_input"]),
        _card("Candidate tools with no recorded calls", coverage["unobserved_candidate_tools"]),
        _card("Tools added", catalog["added"]), _card("Tools removed", catalog["removed"]),
    ])
    script_hash = b64encode(sha256(_SCRIPT.encode("utf-8")).digest()).decode("ascii")
    return f'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'sha256-{script_hash}'; base-uri 'none'; form-action 'none'">
<title>{_text(headline)} | MCP CallWitness</title><style>{_CSS}</style></head><body>
<header class="mast"><div class="wrap"><span class="brand"><span class="mark" aria-hidden="true"><i></i><i></i><i></i></span>MCP CallWitness</span>
<nav aria-label="Report sections"><a href="#evidence">Call evidence</a> <a href="#catalog">Catalog</a></nav></div></header>
<main class="wrap"><section class="overview" aria-labelledby="headline"><div class="hero">
<div class="kicker">Input compatibility report</div><h1 id="headline">{_text(headline)}</h1>
<p>{_text(description)}</p></div><dl class="metrics">{metric_html}</dl></section>
<section class="evidence" aria-labelledby="evidence"><h2 id="evidence">Call evidence</h2>
<p class="intro">Previously accepted inputs can regress or remain valid. Previously rejected inputs can recover or remain invalid.</p>
<div class="filters" role="group" aria-label="Filter calls by impact" hidden>{' '.join(filters)}</div>
<span id="count" class="sr-only" role="status" aria-live="polite"></span>
<div class="frame"><table><caption class="sr-only">Recorded calls and their baseline and candidate validation results</caption>
<thead><tr><th scope="col">Call / tool</th><th scope="col">Workflow</th><th scope="col">Baseline</th>
<th scope="col">Candidate</th><th scope="col">Impact</th></tr></thead><tbody>{rows}</tbody></table></div></section>
<section class="catalog" aria-labelledby="catalog"><h2 id="catalog">Catalog coverage</h2>
<p class="intro">Changes outside the recorded inputs may affect other callers.</p>
<div class="catalog-grid">{cards}</div></section></main>
<footer><div class="wrap">MCP CallWitness · Evidence format v{_text(report["version"])} · Offline input validation</div></footer>
<script>{_SCRIPT}</script></body></html>'''
