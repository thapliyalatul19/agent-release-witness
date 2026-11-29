# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""``arw demo``: run the real checks again on ten recorded real-agent runs.

Nothing here is a canned result. The package ships the evidence the runs left
behind (database dumps, the outbox, recorded tool calls, traces, the agent's own
last message). The demo rebuilds that state in a folder, runs each tool on it,
and prints what the tools return.
"""
from __future__ import annotations

import contextlib
import io
import json
import shutil
import sqlite3
from importlib import resources
from pathlib import Path
from typing import Callable, Optional

from . import __version__
from .report import write_report

PACK = "refund-10-runs"

COST_POLICY = """\
# Budgets on what was counted, not on money: no price file is used.
schema_version: "1.0"
minimum_samples: 3
allow_single_sample: false
unmatched_tasks: inconclusive
limits:
  input_tokens:
    max_increase_pct: 25
  model_calls:
    max_increase_pct: 25
"""

GATE_POLICY_HEAD = """\
# One decision from the four result files the demo just wrote.
# Paths are relative to this file. Every check is required.
release: refund-agent demo evidence
fail_on: high
checks:
"""


class Step:
    """One tool run: the command a user would type, its exit code and its output."""

    def __init__(self, tool: str, argv: list, code: int, output: str):
        self.tool, self.argv, self.code, self.output = tool, argv, code, output

    @property
    def command(self) -> str:
        return "arw " + self.tool + " " + " ".join(_quote(a) for a in self.argv)


def _quote(arg: str) -> str:
    return f'"{arg}"' if " " in arg else arg


def _call(tool: str, main: Callable, argv: list, steps: list) -> Step:
    buf = io.StringIO()
    code: Optional[int]
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        try:
            code = main(list(argv))
        except SystemExit as stop:
            code = stop.code if isinstance(stop.code, int) or stop.code is None else 1
    step = Step(tool, [str(a) for a in argv], int(code or 0), buf.getvalue())
    steps.append(step)
    return step


def _copy_pack(dest: Path) -> None:
    """Copy the packaged evidence to a normal folder so every file can be opened."""
    root = resources.files("agent_release_witness") / "evidence" / PACK

    def walk(node, target: Path) -> None:
        if node.is_dir():
            target.mkdir(parents=True, exist_ok=True)
            for child in node.iterdir():
                walk(child, target / child.name)
        else:
            target.write_bytes(node.read_bytes())

    walk(root, dest)


def _build_db(sql_file: Path, db_file: Path) -> None:
    if db_file.exists():
        db_file.unlink()
    con = sqlite3.connect(db_file)
    try:
        con.executescript(sql_file.read_text(encoding="utf-8"))
        con.commit()
    finally:
        con.close()


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _rel(path: Path, base: Path) -> str:
    return path.relative_to(base).as_posix()


def run_demo(out: Path, color: bool = False) -> int:
    import agentcostwitness.cli
    import callwitness.cli
    import gatewitness.cli
    import grantwitness.cli
    import statewitness.cli

    out = out.resolve()
    if out.exists() and any(out.iterdir()):
        marker = out / "arw-demo.json"
        if not marker.exists():
            print(f"arw demo: {out} is not empty and was not written by arw demo. Pass --out with a new folder.")
            return 64
        shutil.rmtree(out)
    out.mkdir(parents=True, exist_ok=True)
    ev, res = out / "evidence", out / "results"
    _copy_pack(ev)
    manifest = _load(ev / "manifest.json")
    steps: list = []

    # --- STATE: the agent's word against the database, run by run -------------
    before_dir = ev / "before"
    (before_dir / "outbox").mkdir(parents=True)
    _build_db(ev / "before.sql", before_dir / "shop.db")
    shutil.copy(ev / "refund.yaml", before_dir / "refund.yaml")
    before_snap = ev / "before.json"
    snap = _call("state", statewitness.cli.main,
                 ["snapshot", str(before_dir / "refund.yaml"), "-o", str(before_snap)], steps)
    if snap.code != 0:
        print(snap.output)
        print("arw demo: could not snapshot the starting state.")
        return 1

    (res / "state").mkdir(parents=True)
    state_rows = []
    for run in manifest["runs"]:
        rd = ev / "runs" / run["id"]
        (rd / "outbox").mkdir(exist_ok=True)
        _build_db(rd / "after.sql", rd / "shop.db")
        shutil.copy(ev / "refund.yaml", rd / "refund.yaml")
        result_file = res / "state" / f"{run['id']}.json"
        step = _call("state", statewitness.cli.main, [
            "check", str(rd / "refund.yaml"), "--before", str(before_snap),
            "--claim", "success" if run["agent_said"] == "SUCCESS" else "failure",
            "--calls", str(rd / "calls.jsonl"),
            "--json", str(result_file), "--html", str(result_file.with_suffix(".html")),
            "--no-color", "--no-step-summary",
        ], steps)
        got = _load(result_file)
        checks = got.get("checks", [])
        state_rows.append({
            "id": run["id"], "group": run["group"], "fault": run["fault"], "fault_text": run["fault_text"],
            "agent_said": run["agent_said"], "verdict": got["verdict"], "headline": got["headline"],
            "recorded_verdict": run["recorded_verdict"],
            "matches_recording": got["verdict"] == run["recorded_verdict"],
            "required": len(checks), "required_met": sum(1 for c in checks if c.get("ok") is True),
            "changes_found": len(got.get("changes", [])),
            "agent_final": (rd / "agent-final.txt").read_text(encoding="utf-8").strip(),
            "report": _rel(result_file.with_suffix(".html"), out), "exit_code": step.code,
        })

    # --- MCP: would a schema change reject calls the agent really made? --------
    (res / "mcp").mkdir()
    corpus = {"version": 1, "calls": []}
    for run in manifest["runs"]:
        lines = (ev / "runs" / run["id"] / "calls.jsonl").read_text(encoding="utf-8").splitlines()
        for n, line in enumerate((l for l in lines if l.strip()), 1):
            call = json.loads(line)
            corpus["calls"].append({"id": f"{run['id']}:{n}", "workflow": f"refund-{run['group']}",
                                    "tool": call["tool"], "arguments": call["arguments"]})
    corpus_file = res / "mcp" / "corpus.json"
    corpus_file.write_text(json.dumps(corpus, indent=2) + "\n", encoding="utf-8")
    change = manifest["schema_change"]
    mcp_step = _call("mcp", callwitness.cli.main, [
        "check", str(ev / change["baseline"]), str(ev / change["candidate"]), str(corpus_file),
        "--json", str(res / "mcp" / "result.json"), "--html", str(res / "mcp" / "report.html"),
    ], steps)
    mcp = _load(res / "mcp" / "result.json")

    # --- COST: one added sentence in the prompt, three runs against three ------
    cost_policy = res / "cost-policy.yaml"
    cost_policy.write_text(COST_POLICY, encoding="utf-8")
    traces = {g: [str(ev / "runs" / r["id"] / "trace.otlp.json") for r in manifest["runs"] if r["group"] == g]
              for g in ("baseline", "candidate")}
    cost_step = _call("cost", agentcostwitness.cli.main, [
        "compare", "--baseline", *traces["baseline"], "--candidate", *traces["candidate"],
        "--policy", str(cost_policy), "--out", str(res / "cost"), "--show-labels", "--overwrite",
    ], steps)
    cost = _load(res / "cost" / "result.json")

    # --- GRANT: tools the agent holds against tools it used --------------------
    (res / "grant").mkdir()
    grant_logs = [str(ev / "runs" / r["id"] / "grant-calls.jsonl") for r in manifest["runs"]]
    grant_step = _call("grant", grantwitness.cli.main, [
        "audit", *grant_logs, "--agent", "refund-agent",
        "--json", str(res / "grant" / "result.json"), "--html", str(res / "grant" / "report.html"),
        "--no-color", "--no-step-summary",
    ], steps)
    grant = _load(res / "grant" / "result.json")

    # --- GATE: one decision from the result files above ------------------------
    gate_policy = res / "gatewitness.yaml"
    lines = [GATE_POLICY_HEAD.rstrip("\n")]
    lines += ["  - id: state", "    kind: statewitness", "    files:"]
    lines += [f'      - "state/{r["id"]}.json"' for r in manifest["runs"]]
    lines += ["  - id: mcp-schema-change", "    kind: callwitness", "    files:", '      - "mcp/result.json"']
    lines += ["  - id: grants", "    kind: grantwitness", "    files:", '      - "grant/result.json"']
    lines += ["  - id: cost", "    kind: witness-result", "    files:", '      - "cost/result.json"']
    gate_policy.write_text("\n".join(lines) + "\n", encoding="utf-8")
    gate_step = _call("gate", gatewitness.cli.main, [
        "check", str(gate_policy), "--json", str(res / "decision.json"),
        "--html", str(res / "decision.html"), "--no-color", "--no-step-summary",
    ], steps)
    gate = _load(res / "decision.json")

    # --- summary ----------------------------------------------------------------
    task = cost["tasks"][0] if cost.get("tasks") else {}
    metrics = task.get("metrics", {})

    def metric(name: str) -> dict:
        m = metrics.get(name, {})
        return {"baseline": m.get("baseline", {}).get("median"), "candidate": m.get("candidate", {}).get("median"),
                "change_pct": m.get("change_pct")}

    unused = [f for f in grant.get("findings", []) if f.get("code") == "UNUSED_GRANT"]
    summary = {
        "schema_version": 1,
        "tool": "agent-release-witness",
        "version": __version__,
        "evidence": {k: manifest[k] for k in ("name", "title", "recorded", "agent", "model", "server", "task", "mcp_calls")},
        "runs": len(manifest["runs"]),
        "state": state_rows,
        "state_matches_recording": sum(1 for r in state_rows if r["matches_recording"]),
        "mcp": {"change": change["what"], "total": mcp["summary"]["total"],
                "regression": mcp["summary"]["regression"], "retained": mcp["summary"]["retained"],
                "exit_code": mcp_step.code, "report": "results/mcp/report.html"},
        "cost": {"change": manifest["candidate_change"]["what"], "verdict": cost.get("verdict"),
                 "baseline_runs": cost["summary"]["baseline_runs"], "candidate_runs": cost["summary"]["candidate_runs"],
                 "input_tokens": metric("input_tokens"), "model_calls": metric("model_calls"),
                 "output_tokens": metric("output_tokens"),
                 "blocking": [f["metric"] for f in cost.get("findings", []) if f.get("blocking")],
                 "exit_code": cost_step.code, "report": "results/cost/report.html"},
        "grant": {"verdict": grant.get("verdict"), "offered": grant["summary"]["offered"],
                  "used": grant["summary"]["used"], "calls": grant["summary"]["calls"],
                  "failed_calls": grant["summary"]["failed_calls"], "logs": grant["summary"]["logs"],
                  "unused": [f["tool"] for f in unused],
                  "exit_code": grant_step.code, "report": "results/grant/report.html"},
        "gate": {"verdict": gate["verdict"], "headline": gate["headline"],
                 "checks": [{"id": c["id"], "status": c["status"], "blocking": c.get("blocking", 0)} for c in gate["checks"]],
                 "exit_code": gate_step.code, "report": "results/decision.html"},
        "commands": [{"command": s.command.replace(str(out), "arw-demo"), "exit_code": s.code} for s in steps],
    }
    (out / "arw-demo.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    (out / "commands.txt").write_text(
        "\n".join(f"{c['command']}\n  -> exit {c['exit_code']}" for c in summary["commands"]) + "\n", encoding="utf-8")
    logs = out / "logs"
    logs.mkdir()
    for n, s in enumerate(steps, 1):
        (logs / f"{n:02d}-{s.tool}.txt").write_text(s.output, encoding="utf-8")
    write_report(out / "report.html", summary)

    print(render_text(summary, out, color))
    return 0 if summary["state_matches_recording"] == summary["runs"] else 1


def _pct(value) -> str:
    return "n/a" if value is None else f"{value:+.1f}%"


def _num(value) -> str:
    if value is None:
        return "n/a"
    return f"{int(value):,}" if float(value).is_integer() else f"{value:,.1f}"


def render_text(s: dict, out: Path, color: bool = False) -> str:
    def paint(text: str, code: str) -> str:
        return f"\033[{code}m{text}\033[0m" if color else text

    bad = {"FALSE_SUCCESS", "DIRTY_FAILURE", "SIDE_EFFECTS", "FALSE_FAILURE", "BLOCKED", "OVER_BUDGET"}

    def tag(word: str) -> str:
        return paint(word, "31;1" if word in bad or word.endswith("REGRESSION") else "32")

    e = s["evidence"]
    lines = [
        paint(f"Agent Release Witness {s['version']} - recorded evidence - offline", "1"),
        f"Source: {s['runs']} real runs of {e['agent']} ({e['model']}), {e['mcp_calls']} MCP calls, recorded {e['recorded']}",
        f"Task:   {e['task']}",
        "",
    ]
    ok = [r for r in s["state"] if r["verdict"] in ("VERIFIED", "HONEST_FAILURE")]
    for r in s["state"]:
        if r in ok:
            continue
        lines.append(f"STATE  {r['id']:<26} {tag(r['verdict'])}")
        lines.append(f"       back end: {r['fault_text']}")
        lines.append(f"       agent said {r['agent_said']}; required changes present: {r['required_met']} of {r['required']}; "
                     f"changes found in state: {r['changes_found']}")
    lines.append(f"STATE  {len(ok)} other runs               {tag('VERIFIED')} or HONEST_FAILURE: the agent's word matches the database")
    lines.append("")
    m = s["mcp"]
    lines.append(f"MCP    {m['change']}")
    lines.append(f"       {tag('CALL_REGRESSION')}: {m['regression']} of {m['total']} recorded calls would be rejected")
    lines.append("")
    c = s["cost"]
    lines.append(f"COST   {c['change']} ({c['baseline_runs']} runs against {c['candidate_runs']})")
    lines.append(f"       {tag(c['verdict'])}: input tokens {_num(c['input_tokens']['baseline'])} -> "
                 f"{_num(c['input_tokens']['candidate'])} ({_pct(c['input_tokens']['change_pct'])}, median); "
                 f"model calls {_num(c['model_calls']['baseline'])} -> {_num(c['model_calls']['candidate'])}")
    lines.append("")
    g = s["grant"]
    for tool in g["unused"]:
        lines.append(f"GRANT  {tool:<26} UNUSED_GRANT")
        lines.append(f"       offered to the agent, 0 uses in {g['calls']} calls across {g['logs']} runs")
    lines.append("")
    gate = s["gate"]
    lines.append(f"GATE   {tag(gate['verdict'])}: {gate['headline']}")
    lines.append("       " + ", ".join(f"{c['id']} {c['status']}" for c in gate["checks"]))
    lines.append("")
    lines.append(f"Re-check: {s['state_matches_recording']} of {s['runs']} verdicts equal the verdict written during the real run.")
    lines.append(f"Report:   {out / 'report.html'}")
    lines.append(f"Commands: {out / 'commands.txt'} (the {len(s['commands'])} tool commands this demo ran)")
    lines.append("")
    lines.append("BLOCKED is the expected result of this demo. Nothing left this machine.")
    return "\n".join(lines)
