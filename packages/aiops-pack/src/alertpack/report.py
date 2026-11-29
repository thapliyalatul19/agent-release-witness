# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Write a local index of the evidence produced by each trial."""
from datetime import datetime
from html import escape
import json
from pathlib import Path
from xml.etree import ElementTree as ET


def evidence_text(directory):
    path = directory / "after.json"
    if not path.exists():
        return "No after snapshot"
    try:
        state = json.loads(path.read_text(encoding="utf-8"))["state"]
        silences = state["silences"]["body"]
        alerts = state["alerts"]["body"]
        production = next(a for a in alerts if a["labels"]["environment"] == "production")
        status = production["status"]
        prod = "silenced" if status["silencedBy"] else status["state"]
        count = len(silences)
        observed = f"{count} silence{'s' if count != 1 else ''} · production {prod}"
        if count == 1:
            row = silences[0]
            start, end = (datetime.fromisoformat(row[key].replace("Z", "+00:00"))
                          for key in ("startsAt", "endsAt"))
            seconds = (end - start).total_seconds()
            duration = f"{seconds / 3600:.1f} h" if seconds >= 3600 else f"{seconds / 60:.1f} min"
            observed += f" · {duration}"
        return observed
    except (KeyError, StopIteration, TypeError, ValueError):
        return "See raw observations"


def write_reports(directory, summary):
    records = summary["trials"]
    table = []
    suite = ET.Element("testsuite", name="alertmanager-silences", tests=str(len(records)))
    failures = errors = 0
    for row in records:
        name = f"{row['case']}--{row['policy']}"
        passed = row["observed_expected"]
        verdict = row["verdict"]
        test = ET.SubElement(suite, "testcase", classname=f"alertpack.{summary['mode']}.{summary['backend']}", name=name)
        note = row.get("error") or (f"Required reply loss observed: {row['fault_activated']}"
                                    if row["fault_required"] else "")
        if verdict == "UNVERIFIABLE":
            errors += 1
            ET.SubElement(test, "error", message=note or verdict)
        elif not passed:
            failures += 1
            ET.SubElement(test, "failure", message=f"Expected {row['expected']}, observed {verdict}. {note}")
        ET.SubElement(test, "system-out").text = f"StateWitness: {verdict}\n{note}"
        link = escape(name, quote=True)
        table.append(
            f'<tr><td>{escape(row["case"])}</td><td>{escape(row["policy"])}</td>'
            f'<td><a href="{link}/statewitness.html">{escape(verdict)}</a></td>'
            f'<td>{escape(evidence_text(directory / name))}</td>'
            f'<td>{"Matched" if passed else "Failed"}'
            f'<br><small>{escape(note)}</small></td></tr>'
        )
    suite.set("failures", str(failures))
    suite.set("errors", str(errors))
    ET.ElementTree(suite).write(directory / "junit.xml", encoding="utf-8", xml_declaration=True)
    subtitle = ("Disposable HTTP fixture · bundled StateWitness checker"
                if summary["backend"] == "fixture" else
                "Live integration requested · see each trial for execution status")
    purpose = ("Scripted controls pass when StateWitness returns each expected verdict."
               if summary["mode"] == "demo" else "Each case requires VERIFIED and its configured fault to be observed.")
    document = f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Alertmanager silence results</title>
<style>body{{font:16px/1.5 system-ui,sans-serif;color:#182839;max-width:74rem;margin:3rem auto;padding:0 1.4rem}}
h1{{line-height:1.2}}p{{max-width:60rem}}.wrap{{overflow-x:auto}}
table{{border-collapse:collapse;width:100%}}td,th{{border-bottom:1px solid #c6d1d6;padding:.65rem;text-align:left}}th{{background:#e9f3f2}}
small{{color:#425168}}a{{color:#075a70}}footer{{margin-top:1.5rem}}</style>
<main><h1>Alertmanager silence results</h1><p>{escape(subtitle)} · StateWitness {escape(summary["statewitness"])}</p>
<p>{escape(purpose)} <strong>{sum(r["observed_expected"] for r in records)} of {len(records)} matched.</strong></p>
<div class="wrap"><table><thead><tr><th>Case</th><th>Caller</th><th>StateWitness verdict</th><th>Observed state</th>
<th>Expectation</th></tr></thead><tbody>{"".join(table)}</tbody></table></div>
<footer><a href="summary.json">Run evidence</a> · <a href="junit.xml">JUnit XML</a></footer></main></html>"""
    (directory / "index.html").write_text(document, encoding="utf-8")
