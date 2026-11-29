# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Self-contained HTML representation; all links stay inside this document."""
from html import escape


def esc(value):
    return escape(str(value), quote=True)


def count_label(number, noun):
    return f"{number} {noun}" + ("" if number == 1 else "s")


def duration(ns):
    if ns < 1_000:
        return f"{ns} ns"
    for divisor, unit in ((1_000_000_000, "s"), (1_000_000, "ms"), (1_000, "µs")):
        if ns >= divisor:
            return f"{ns / divisor:.3f}".rstrip("0").rstrip(".") + " " + unit


_VERDICTS = {
    "multiple_records_observed": "Multiple records observed",
    "one_record_observed": "One record observed",
    "unconfirmed": "Outcome unconfirmed",
}


def outcome_line(report):
    ops = report["operations"]
    if report.get("transcript") and not ops:
        return report["transcript"]["summary_line"]
    if not ops:
        if report["mapping_state"] == "no_matching_attempts":
            return "No attempts matched the mapping"
        errors = sum(span["status"] == "ERROR" for span in report["timeline"])
        if errors:
            noun = "span" if errors == 1 else "spans"
            return f"{errors} {noun} reported an error"
        return "Trace timeline"
    if len(ops) > 1:
        return f"{len(ops)} mapped operations"
    return _VERDICTS[ops[0]["outcome"]]


def _link(span_id, label=None):
    return f'<a class="ref" href="#s-{esc(span_id)}">{esc(label or span_id)}</a>'


def _op_html(op):
    attempts = ", ".join(_link(a["span_id"], f'Attempt {a["number"]}') for a in op["attempt_spans"])
    receipts = "".join(
        f'<li>{esc(row["record"])} · {_link(row["span_id"])} · event {row["event_index"]}</li>'
        for row in op["receipts"]
    )
    return (
        f'<article class="op"><h3>{esc(op["id"])} <span>{esc(_VERDICTS[op["outcome"]])}</span></h3>'
        f'<p>{attempts}</p><p>{count_label(op["receipt_count"], "distinct record ID")} in '
        f'{count_label(len(op["receipts"]), "linked receipt event")}.</p>'
        + (f'<ul class="receipts">{receipts}</ul>' if receipts else "") + "</article>"
    )


def _findings(report):
    items = []
    for finding in report["findings"]:
        refs = " ".join(_link(ref) for ref in finding["span_ids"])
        indices = finding.get("event_indices", [])
        events = " · event " + ", ".join(str(i) for i in indices) if indices else ""
        items.append(
            f'<li><h3>{esc(finding["title"])}</h3><p>{esc(finding["detail"])}</p>'
            f'<div class="refs">{refs}{esc(events)}</div></li>'
        )
    if items:
        return '<ol class="findings">' + "".join(items) + "</ol>"
    return "<p>No supported finding was identified in the supplied spans.</p>"


def _transcript_groups(report):
    info = report.get("transcript")
    if not info or not info["groups"]:
        return ""
    rows = "".join(
        f'<tr><td>{esc(g["tool"])}</td><td>{esc(g["error_class"].replace("_", " "))}</td><td>{g["count"]}</td>'
        f'<td><code>{esc(g["first_ref"])}</code></td><td><code>{esc(g["last_ref"])}</code></td></tr>'
        for g in info["groups"])
    return ('<h2>Errored calls by tool and class</h2><div class="tablewrap"><table><thead><tr><th>Tool</th><th>Class</th>'
            '<th>Calls</th><th>First</th><th>Last</th></tr></thead><tbody>' + rows + '</tbody></table></div>')


def _timeline(report):
    rows = []
    known = {s["span_id"] for s in report["timeline"]}
    for s in report["timeline"]:
        parent = s["parent_id"]
        parent_link = _link(parent) if parent in known else (esc(parent) + " (absent)" if parent else "—")
        state = "error" if s["status"] == "ERROR" else "ordinary"
        rows.append(
            f'<tr id="s-{esc(s["span_id"])}"><td>+{esc(duration(s["start_offset_ns"]))}</td>'
            f'<td><b>{esc(s["operation"])}</b><small>{esc(s["service"])} · '
            f'{esc(s["kind"])} · {esc(s["category"])}</small></td>'
            f'<td>{esc(duration(s["duration_ns"]))}</td><td class="{state}">{esc(s["status"])}</td>'
            f'<td><code>{esc(s["span_id"])}</code><small>Parent {parent_link}</small>'
            f'<small class="source">{esc(s["source"])}</small></td></tr>'
        )
    return "".join(rows)


_STYLE = """
:root{color-scheme:light;--ink:#192b32;--muted:#465b63;--line:#c3d1d2;--paper:#fff;--teal:#116455}
*{box-sizing:border-box}
body{margin:0;color:var(--ink);background:#f0f4f3;font:16px/1.5 system-ui,sans-serif}
main{max-width:1160px;background:var(--paper);margin:2rem auto;padding:2.4rem clamp(1.1rem,4vw,4rem) 3rem;border-top:5px solid var(--teal)}
header{border-bottom:1px solid var(--line);padding-bottom:1.25rem}
.brand{font-size:.85rem;letter-spacing:.045em;font-weight:750;color:var(--teal);margin:0}
h1{font-size:clamp(2rem,4.6vw,3.7rem);line-height:1.06;letter-spacing:-.045em;margin:.55rem 0 1rem}
h2{font-size:1.35rem;letter-spacing:-.025em;margin:1.8rem 0 .65rem}
h3{font-size:1rem;margin:0;line-height:1.4}
p{margin:.35rem 0}
.meta,small,.refs,footer{color:var(--muted);font-size:.86rem}
code,.ref,.source{font-family:ui-monospace,monospace;overflow-wrap:anywhere}
.ref{color:#075d60;text-underline-offset:2px}
.meta code{color:var(--ink)}
.summary{font-size:1.03rem;max-width:78ch}
.op{border-left:3px solid var(--teal);background:#eff6f3;padding:.85rem 1.1rem;margin:.6rem 0}
.op h3 span{font-weight:500;color:var(--muted);margin-left:.75rem}
.receipts{font-size:.88rem;margin:.5rem 0 0}
.findings{padding:0;margin:0;list-style:none;display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,260px),1fr));gap:.65rem}
.findings li{padding:.75rem 1rem;border:1px solid var(--line);min-width:0}
.findings p{font-size:.92rem}.refs{margin-top:.5rem}.refs a{margin-right:.25rem}
.tablewrap{overflow-x:auto}
table{width:100%;border-collapse:collapse;text-align:left;font-size:.88rem}
td,th{padding:.6rem .55rem;border-bottom:1px solid var(--line);vertical-align:top}
td:first-child,td:nth-child(3){white-space:nowrap;font-variant-numeric:tabular-nums}
th{background:#e9efee;font-weight:650}tr:target{background:#fff0ac}
td small{display:block;font-size:.74rem}.error{color:#9a3027;font-weight:750}
footer{margin-top:1.4rem;padding-top:1rem;border-top:1px solid var(--line)}
@media(max-width:640px){main{margin:0}table{min-width:710px}}
@media print{main{margin:0;max-width:none;padding:.6rem}body{background:white}.findings li,tr{break-inside:avoid}.tablewrap{overflow:visible}table{min-width:0}}
"""


def render_html(report):
    state = report["mapping_state"]
    summary = {
        "not_supplied": "This report covers the recorded execution. A receipt mapping is required "
                        "to assess whether a write produced multiple records.",
        "no_matching_attempts": "A receipt mapping was supplied. No client span matched its operation "
                                "ID and attempt fields. The write outcome is unconfirmed.",
        "matched": "The mapping describes a write expected to create one record. Counts below are "
                   "distinct IDs observed in linked service receipts. The export may be incomplete.",
    }[state]
    if state == "not_supplied":
        categories = [span["category"] for span in report["timeline"]]
        counts = []
        for category in ("model", "tool", "http"):
            n = categories.count(category)
            if n:
                name = "HTTP" if category == "http" else category
                counts.append(f"{n} {name} " + ("span" if n == 1 else "spans"))
        if counts:
            summary = "The export includes " + ", ".join(counts) + ". " + (
                "Business outcomes require a mapping to the writer's receipts.")
    groups = "".join(_op_html(op) for op in report["operations"])
    section = f'<h2>Write evidence</h2>{groups}' if groups else ""
    labels = ("Original service and span names are visible." if report["labels_included"]
              else "Service and span names use aliases.")
    case_labels = {
        "duplicate": "Synthetic ticket service · lost acknowledgment",
        "client-only": "Synthetic ticket service · client-only export",
        "fixed": "Synthetic ticket service · idempotency enabled",
    }
    context = case_labels.get(report.get("example_case"))
    subtitle = f'<p class="meta">{esc(context)}</p>' if context else ""
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>{esc(outcome_line(report))} · Agent Incident Forensics</title><style>{_STYLE}</style></head>
<body><main><header><p class="brand">Agent Incident Forensics</p>
{subtitle}<h1>{esc(outcome_line(report))}</h1><p class="summary">{esc(summary)}</p>
<p class="meta">Trace <code>{esc(report["trace_id"])}</code> · {count_label(report["span_count"], "span")} ·
{esc(duration(report["duration_ns"]))} elapsed · {count_label(len(report["findings"]), "finding")}</p></header>
{section}<h2>Findings</h2>{_findings(report)}{_transcript_groups(report)}
<h2>Span timeline</h2><div class="tablewrap"><table><thead><tr><th>Start</th><th>Operation</th><th>Duration</th><th>Status</th><th>Source span</th></tr></thead>
<tbody>{_timeline(report)}</tbody></table></div>
<footer>{labels} Trace and span IDs are preserved for lookup. Source positions and event indices start at zero.
Elapsed times use the timestamps in the export.</footer></main></body></html>"""
