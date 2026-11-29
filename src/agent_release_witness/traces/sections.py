# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""A tiny document model for the transcript reports: sections of paragraphs and tables.

``grant audit`` over sessions and ``forensics survey`` both produce the same kind of report: a
title, a few summary lines, then sections that are mostly tables. One model renders to terminal
text, Markdown and a self-contained HTML page, so the three formats can never disagree.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from html import escape
from typing import List, Optional, Sequence


@dataclass
class Table:
    headers: Sequence[str]
    rows: List[Sequence]
    note: Optional[str] = None
    numeric: Sequence[int] = ()  # column indexes to right-align


@dataclass
class Section:
    title: str
    lines: List[str] = field(default_factory=list)
    tables: List[Table] = field(default_factory=list)


@dataclass
class Document:
    title: str
    summary: List[str]
    sections: List[Section]
    footer: List[str] = field(default_factory=list)


def _cell(value) -> str:
    return "" if value is None else str(value)


def to_text(doc: Document, width: int = 118) -> str:
    out = [doc.title, "=" * min(len(doc.title), width)]
    out += list(doc.summary)
    for sec in doc.sections:
        out += ["", sec.title, "-" * min(len(sec.title), width)]
        out += sec.lines
        for table in sec.tables:
            rows = [[_cell(c) for c in r] for r in table.rows]
            widths = [max([len(str(h))] + [len(r[i]) for r in rows if i < len(r)])
                      for i, h in enumerate(table.headers)]
            widths = [min(w, 46) for w in widths]

            def fmt(cells, widths=widths, numeric=tuple(table.numeric)):
                parts = []
                for i, w in enumerate(widths):
                    text = cells[i] if i < len(cells) else ""
                    text = text if len(text) <= w else text[: w - 1] + "~"
                    parts.append(text.rjust(w) if i in numeric else text.ljust(w))
                return "  " + "  ".join(parts).rstrip()
            out.append(fmt([str(h) for h in table.headers]))
            out.append("  " + "  ".join("-" * w for w in widths))
            out += [fmt(r) for r in rows]
            if table.note:
                out.append("  " + table.note)
    if doc.footer:
        out += [""] + list(doc.footer)
    return "\n".join(out) + "\n"


def _md_escape(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def to_markdown(doc: Document) -> str:
    out = [f"# {doc.title}", ""]
    out += [f"{line}  " for line in doc.summary]
    for sec in doc.sections:
        out += ["", f"## {sec.title}", ""]
        out += [f"{line}  " for line in sec.lines]
        for table in sec.tables:
            out.append("")
            out.append("| " + " | ".join(_md_escape(str(h)) for h in table.headers) + " |")
            out.append("| " + " | ".join("---:" if i in table.numeric else "---" for i in range(len(table.headers))) + " |")
            for row in table.rows:
                out.append("| " + " | ".join(_md_escape(_cell(c)) for c in row) + " |")
            if table.note:
                out += ["", f"_{table.note}_"]
    if doc.footer:
        out += ["", *[f"{line}  " for line in doc.footer]]
    return "\n".join(out) + "\n"


_STYLE = """
:root{color-scheme:light;--ink:#192b32;--muted:#465b63;--line:#c3d1d2;--paper:#fff;--teal:#116455}
*{box-sizing:border-box}
body{margin:0;color:var(--ink);background:#f0f4f3;font:16px/1.5 system-ui,sans-serif}
main{max-width:1160px;background:var(--paper);margin:2rem auto;padding:2.2rem clamp(1.1rem,4vw,3.5rem) 3rem;border-top:5px solid var(--teal)}
h1{font-size:clamp(1.7rem,4vw,2.6rem);line-height:1.1;letter-spacing:-.03em;margin:.2rem 0 1rem}
h2{font-size:1.25rem;margin:1.8rem 0 .5rem}
p{margin:.3rem 0}.muted,footer{color:var(--muted);font-size:.88rem}
.tablewrap{overflow-x:auto;margin:.6rem 0}
table{width:100%;border-collapse:collapse;text-align:left;font-size:.88rem}
td,th{padding:.45rem .55rem;border-bottom:1px solid var(--line);vertical-align:top}
th{background:#e9efee;font-weight:650}td.n,th.n{text-align:right;font-variant-numeric:tabular-nums}
footer{margin-top:1.4rem;padding-top:1rem;border-top:1px solid var(--line)}
@media(max-width:640px){main{margin:0}table{min-width:620px}}
"""


def to_html(doc: Document) -> str:
    e = lambda v: escape(_cell(v), quote=True)  # noqa: E731
    body = [f"<h1>{e(doc.title)}</h1>"] + [f"<p>{e(line)}</p>" for line in doc.summary]
    for sec in doc.sections:
        body.append(f"<h2>{e(sec.title)}</h2>")
        body += [f"<p>{e(line)}</p>" for line in sec.lines]
        for table in sec.tables:
            head = "".join(f'<th class="{"n" if i in table.numeric else ""}">{e(h)}</th>'
                           for i, h in enumerate(table.headers))
            rows = "".join("<tr>" + "".join(f'<td class="{"n" if i in table.numeric else ""}">{e(c)}</td>'
                                             for i, c in enumerate(row)) + "</tr>" for row in table.rows)
            body.append(f'<div class="tablewrap"><table><thead><tr>{head}</tr></thead><tbody>{rows}</tbody></table></div>')
            if table.note:
                body.append(f'<p class="muted">{e(table.note)}</p>')
    if doc.footer:
        body.append("<footer>" + "".join(f"<p>{e(line)}</p>" for line in doc.footer) + "</footer>")
    return (
        '<!doctype html>\n<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'unsafe-inline'; "
        "base-uri 'none'; form-action 'none'\">"
        f"<title>{e(doc.title)}</title><style>{_STYLE}</style></head><body><main>" + "".join(body)
        + "</main></body></html>\n")
