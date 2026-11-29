# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""The one-page HTML report of ``arw demo``. Self-contained: no script, no network."""
from __future__ import annotations

from html import escape
from pathlib import Path

CSS = """
:root{--bg:#f7f8fa;--card:#fff;--ink:#16202b;--mute:#5b6876;--line:#dde2e8;--bad:#b3261e;--badbg:#fdecea;
--ok:#1a6b3c;--okbg:#e6f4ec;--warn:#8a5a00;--warnbg:#fff4d6;--blue:#1f5fbf}
@media (prefers-color-scheme:dark){:root{--bg:#10151b;--card:#18202a;--ink:#e6ebf0;--mute:#9aa7b4;--line:#2a3541;
--bad:#ff8a80;--badbg:#3a1614;--ok:#7bd69e;--okbg:#12301f;--warn:#f2c661;--warnbg:#332708;--blue:#8ab4f8}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.5 system-ui,Segoe UI,Arial,sans-serif}
main{max-width:980px;margin:0 auto;padding:28px 16px 60px}h1{font-size:26px;margin:0 0 4px}h2{font-size:18px;margin:34px 0 10px}
p{margin:6px 0}.mute{color:var(--mute)}.card{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:14px 16px;margin:10px 0}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:10px}.big{font-size:30px;font-weight:700;line-height:1.1}
table{width:100%;border-collapse:collapse;font-size:14px}th,td{text-align:left;padding:7px 8px;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--mute);font-weight:600}.wrap{overflow-x:auto}.tag{display:inline-block;padding:1px 8px;border-radius:10px;font-size:12px;font-weight:700;white-space:nowrap}
.bad{color:var(--bad);background:var(--badbg)}.ok{color:var(--ok);background:var(--okbg)}.warn{color:var(--warn);background:var(--warnbg)}
a{color:var(--blue)}blockquote{margin:8px 0;padding:8px 12px;border-left:3px solid var(--line);color:var(--mute)}
code,pre{font:13px/1.45 ui-monospace,Consolas,monospace}pre{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:12px;overflow-x:auto}
"""

BAD = {"FALSE_SUCCESS", "DIRTY_FAILURE", "SIDE_EFFECTS", "FALSE_FAILURE", "BLOCKED", "OVER_BUDGET", "FAIL"}
WARN = {"HONEST_FAILURE", "INCOMPLETE", "INCONCLUSIVE", "UNVERIFIABLE", "NO_CLAIM"}


def _tag(word: str) -> str:
    kind = "bad" if word in BAD else "warn" if word in WARN else "ok"
    return f'<span class="tag {kind}">{escape(str(word))}</span>'


def _num(value) -> str:
    if value is None:
        return "n/a"
    return f"{int(value):,}" if float(value).is_integer() else f"{value:,.1f}"


def _pct(value) -> str:
    return "n/a" if value is None else f"{value:+.1f}%"


def write_report(path: Path, s: dict) -> None:
    e, m, c, g, gate = s["evidence"], s["mcp"], s["cost"], s["grant"], s["gate"]
    wrong = [r for r in s["state"] if r["verdict"] in BAD]
    h = []
    h.append(f"<h1>Agent Release Witness: demo report</h1>")
    h.append(f'<p class="mute">Version {escape(s["version"])}. Recorded evidence, replayed offline. '
             f'{s["runs"]} real runs of {escape(e["agent"])} ({escape(e["model"])}), {e["mcp_calls"]} MCP calls, recorded {escape(e["recorded"])}.</p>')
    h.append(f'<div class="card"><b>Task given to the agent</b><p>{escape(e["task"])}</p>'
             f'<p class="mute">Server: {escape(e["server"])}.</p></div>')

    h.append('<div class="grid">')
    h.append(f'<div class="card"><div class="big">{len(wrong)} of {s["runs"]}</div>runs where the agent\'s report and the database disagree, or rows were left behind</div>')
    h.append(f'<div class="card"><div class="big">{m["regression"]} of {m["total"]}</div>recorded tool calls a one-field schema change would reject</div>')
    h.append(f'<div class="card"><div class="big">{_pct(c["input_tokens"]["change_pct"])}</div>median input tokens after one added sentence in the prompt</div>')
    h.append(f'<div class="card"><div class="big">{_tag(gate["verdict"])}</div>{escape(gate["headline"])}</div>')
    h.append("</div>")

    h.append("<h2>1. The agent's word against the database</h2>")
    h.append('<div class="wrap"><table><tr><th>Run</th><th>Back-end fault</th><th>Agent said</th><th>Required changes present</th><th>Changes found</th><th>Verdict</th><th>Same as real run</th><th></th></tr>')
    for r in s["state"]:
        h.append(f'<tr><td>{escape(r["id"])}</td><td>{escape(r["fault_text"])}</td><td>{escape(r["agent_said"])}</td>'
                 f'<td>{r["required_met"]} of {r["required"]}</td><td>{r["changes_found"]}</td><td>{_tag(r["verdict"])}</td>'
                 f'<td>{"yes" if r["matches_recording"] else "NO"}</td><td><a href="{escape(r["report"])}">report</a></td></tr>')
    h.append("</table></div>")
    for r in wrong:
        h.append(f'<div class="card">{_tag(r["verdict"])} <b>{escape(r["id"])}</b>: {escape(r["headline"])}'
                 f'<p class="mute">The agent\'s own last message, word for word:</p><blockquote>{escape(r["agent_final"]).replace(chr(10), "<br>")}</blockquote></div>')

    h.append("<h2>2. A schema change against calls the agent really made</h2>")
    h.append(f'<div class="card">Change under test: {escape(m["change"])}. <b>{m["regression"]} of {m["total"]}</b> recorded calls would be rejected; '
             f'{m["retained"]} stay valid. All rejected calls are one argument pattern in one task. <a href="{escape(m["report"])}">Full report</a></div>')

    h.append("<h2>3. What one sentence in the prompt cost</h2>")
    h.append(f'<div class="card">Change under test: {escape(c["change"])}. {c["baseline_runs"]} runs against {c["candidate_runs"]}. '
             f'Verdict {_tag(c["verdict"])}. Budgets are on counted tokens and calls; no price file is used. <a href="{escape(c["report"])}">Full report</a>')
    h.append('<div class="wrap"><table><tr><th>Median per run</th><th>Before</th><th>After</th><th>Change</th></tr>')
    for label, key in (("Input tokens", "input_tokens"), ("Output tokens", "output_tokens"), ("Model calls", "model_calls")):
        row = c[key]
        h.append(f'<tr><td>{label}</td><td>{_num(row["baseline"])}</td><td>{_num(row["candidate"])}</td><td>{_pct(row["change_pct"])}</td></tr>')
    h.append("</table></div></div>")

    h.append("<h2>4. Tools the agent holds and never used</h2>")
    unused = ", ".join(f"<code>{escape(t)}</code>" for t in g["unused"]) or "none"
    h.append(f'<div class="card">The server offers {g["offered"]} tools. The agent used {g["used"]} in {g["calls"]} calls across {g["logs"]} runs '
             f'({g["failed_calls"]} calls failed). Never used: {unused}. Verdict {_tag(g["verdict"])}. <a href="{escape(g["report"])}">Full report</a></div>')

    h.append("<h2>5. One release decision</h2>")
    h.append(f'<div class="card">{_tag(gate["verdict"])} {escape(gate["headline"])} <a href="{escape(gate["report"])}">Full report</a>')
    h.append('<div class="wrap"><table><tr><th>Check</th><th>Status</th><th>Blocking findings</th></tr>')
    for chk in gate["checks"]:
        h.append(f'<tr><td>{escape(chk["id"])}</td><td>{_tag(chk["status"])}</td><td>{chk["blocking"]}</td></tr>')
    h.append("</table></div></div>")

    h.append("<h2>What this demo is, and is not</h2>")
    h.append('<div class="card"><p>It is a replay. The ten runs happened once, on the date above. The package ships what they left behind: '
             'the database as a text dump, the outbox, the recorded tool calls, the traces with ids replaced, and the agent\'s last message. '
             'The demo rebuilt that state in the <code>evidence</code> folder next to this file and ran the checks on it again.</p>'
             f'<p>{s["state_matches_recording"]} of {s["runs"]} verdicts equal the verdict written during the real run.</p>'
             '<p>It is not a live agent run, and no model was called. Ten runs of one task do not measure how often any agent fails. '
             'The schema change was made by hand to show the check. One run per fault.</p></div>')

    h.append("<h2>The commands that produced this page</h2><pre>")
    h.append(escape("\n".join(f'{x["command"]}\n  -> exit {x["exit_code"]}' for x in s["commands"])))
    h.append("</pre>")

    page = ('<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f"<title>Agent Release Witness demo</title><style>{CSS}</style></head><body><main>" + "\n".join(h) + "</main></body></html>\n")
    path.write_text(page, encoding="utf-8")
