# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Draw the "stack so far" picture for each part of the guide.

Writes stack-1.svg ... stack-7.svg next to this file. Part N shows tools 1..N
in place, tool N highlighted, and the later tools as faint dashed outlines.

    python make_stack.py
"""
from pathlib import Path

HERE = Path(__file__).parent
W, H = 980, 470

# The system under test: (label, sub-label, y)
FLOW = [
    ("Employee", "asks for a ticket", 30),
    ("Help-desk assistant", "the agent; says what it did", 115),
    ("Ticket tools", "MCP server", 200),
    ("Ticket system", "where tickets are stored", 285),
    ("Operations agent", "silences alerts in monitoring", 385),
]
FX, FW, FH = 40, 220, 54

# The checks: number -> (name, what it looks at, y, index of the flow box it attaches to)
TOOLS = {
    4: ("CostWitness", "traces: tokens, calls, cost per task", 78, 1),
    5: ("Incident Forensics", "traces: what happened, in order", 132, 1),
    2: ("MCP CallWitness", "old calls against the new tool schema", 186, 2),
    3: ("GrantWitness", "tools offered, allowed and used", 240, 2),
    1: ("StateWitness", "the records, before and after", 294, 3),
    6: ("AIOps Pack", "a lost reply, injected on purpose", 390, 4),
}
TX, TW, TH = 340, 290, 44
GX, GW = 720, 220          # the gate, tool 7
GY0, GY1 = 78, 434

INK = "#1c2333"
MUTED = "#5b6475"
LINE = "#8a93a6"
FAINT = "#c3c8d4"
FAINT_TEXT = "#a3a9b8"
ON_FILL, ON_STROKE = "#eef3ff", "#2f5fd0"
NOW_FILL = "#2f5fd0"
BOX_FILL, BOX_STROKE = "#f5f6f9", "#6b7385"


def esc(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def draw(part: int) -> str:
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" '
        f'role="img" aria-labelledby="t d" font-family="Segoe UI, Helvetica, Arial, sans-serif">',
        f'<title id="t">The stack after part {part}</title>',
        f'<desc id="d">The help-desk assistant, its ticket tools and the ticket system, with checks 1 to {part} '
        f'of Agent Release Witness in place.</desc>',
        f'<rect x="0.5" y="0.5" width="{W - 1}" height="{H - 1}" rx="10" fill="#ffffff" stroke="#d9dce4"/>',
    ]

    # arrows down the flow (employee -> assistant -> tools -> system)
    for (_, _, y0), (_, _, y1) in zip(FLOW[:3], FLOW[1:4]):
        x = FX + FW / 2
        out.append(f'<line x1="{x}" y1="{y0 + FH}" x2="{x}" y2="{y1 - 6}" stroke="{LINE}" stroke-width="1.5"/>')
        out.append(f'<path d="M{x - 5} {y1 - 7} L{x} {y1} L{x + 5} {y1 - 7} Z" fill="{LINE}"/>')

    ops_on = part >= 6
    for i, (label, sub, y) in enumerate(FLOW):
        faint = i == 4 and not ops_on
        stroke = FAINT if faint else BOX_STROKE
        fill = "none" if faint else BOX_FILL
        dash = ' stroke-dasharray="5 4"' if faint else ""
        ink = FAINT_TEXT if faint else INK
        sub_ink = FAINT_TEXT if faint else MUTED
        out.append(f'<rect x="{FX}" y="{y}" width="{FW}" height="{FH}" rx="7" fill="{fill}" stroke="{stroke}"{dash}/>')
        out.append(f'<text x="{FX + FW / 2}" y="{y + 23}" text-anchor="middle" font-size="15" font-weight="600" fill="{ink}">{esc(label)}</text>')
        out.append(f'<text x="{FX + FW / 2}" y="{y + 41}" text-anchor="middle" font-size="12" fill="{sub_ink}">{esc(sub)}</text>')

    # the checks
    for n, (name, reads, y, box) in sorted(TOOLS.items()):
        state = "now" if n == part else ("on" if n < part else "later")
        by = FLOW[box][2] + FH / 2
        cy = y + TH / 2
        link = FAINT if state == "later" else ON_STROKE
        dash = ' stroke-dasharray="5 4"' if state == "later" else ""
        out.append(f'<line x1="{FX + FW}" y1="{by}" x2="{TX}" y2="{cy}" stroke="{link}" stroke-width="1.5"{dash}/>')
        if part >= 7 and state != "later":
            out.append(f'<line x1="{TX + TW}" y1="{cy}" x2="{GX}" y2="{cy}" stroke="{ON_STROKE}" stroke-width="1.5"/>')
        if state == "now":
            fill, stroke, ink, sub_ink = NOW_FILL, NOW_FILL, "#ffffff", "#dfe8ff"
        elif state == "on":
            fill, stroke, ink, sub_ink = ON_FILL, ON_STROKE, INK, MUTED
        else:
            fill, stroke, ink, sub_ink = "none", FAINT, FAINT_TEXT, FAINT_TEXT
        out.append(f'<rect x="{TX}" y="{y}" width="{TW}" height="{TH}" rx="7" fill="{fill}" stroke="{stroke}"{dash}/>')
        out.append(f'<text x="{TX + 14}" y="{y + 19}" font-size="14" font-weight="600" fill="{ink}">[{n}] {esc(name)}</text>')
        out.append(f'<text x="{TX + 14}" y="{y + 36}" font-size="12" fill="{sub_ink}">{esc(reads)}</text>')

    # the gate
    gate_now = part == 7
    if gate_now:
        fill, stroke, ink, sub_ink, dash = NOW_FILL, NOW_FILL, "#ffffff", "#dfe8ff", ""
    else:
        fill, stroke, ink, sub_ink, dash = "none", FAINT, FAINT_TEXT, FAINT_TEXT, ' stroke-dasharray="5 4"'
    gh = GY1 - GY0
    gc = GX + GW / 2
    out.append(f'<rect x="{GX}" y="{GY0}" width="{GW}" height="{gh}" rx="7" fill="{fill}" stroke="{stroke}"{dash}/>')
    out.append(f'<text x="{gc}" y="{GY0 + 34}" text-anchor="middle" font-size="14" font-weight="600" fill="{ink}">[7] GateWitness</text>')
    out.append(f'<text x="{gc}" y="{GY0 + 54}" text-anchor="middle" font-size="12" fill="{sub_ink}">every result, one decision</text>')
    for k, word in enumerate(("PASS", "BLOCKED", "INCOMPLETE")):
        out.append(f'<text x="{gc}" y="{GY0 + 150 + k * 34}" text-anchor="middle" font-size="15" font-weight="600" fill="{ink}">{word}</text>')

    out.append(f'<text x="{FX}" y="{H - 14}" font-size="12" fill="{MUTED}">Part {part} of 7. Solid blue: the check added in this part. '
               f'Light blue: checks already in place. Dashed: still to come.</text>')
    out.append("</svg>")
    return "\n".join(out) + "\n"


def main() -> None:
    for part in range(1, 8):
        (HERE / f"stack-{part}.svg").write_text(draw(part), encoding="utf-8")
    print("wrote stack-1.svg to stack-7.svg")


if __name__ == "__main__":
    main()
