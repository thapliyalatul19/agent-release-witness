# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Synthetic folders of agent transcripts for the streaming reader, summary and mix-shift tests.

Everything is made up: ids, names, folder names and prompt text. Nothing is read from a real session.
"""
import json
import os
from datetime import datetime, timezone

from trace_fixtures import assistant, tool_result, tool_use, usage, user_prompt, write_jsonl

PROMPT_MARKER = "synthetic-prompt-marker-xyzzy"


def _stamp(day, seconds):
    base = int(datetime(2026, 1, day, tzinfo=timezone.utc).timestamp()) + int(seconds)
    return datetime.fromtimestamp(base, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def session_file(directory, n, *, day=3, scale=1, entrypoint="cli", model="synthetic-model-a", calls=3,
                 hours=0.0, subagent_calls=0, session=None):
    """One synthetic Claude Code session. ``scale`` multiplies the first call's cache read."""
    session = session or f"00000000-0000-0000-0000-{n:012d}"
    records = []
    previous = None
    span = hours * 3600
    for i in range(calls):
        t = (span * i / max(calls - 1, 1)) if span else i * 2
        if i == 0:
            records.append(dict(user_prompt(f"u{i}", 0, text=PROMPT_MARKER, session=session), entrypoint=entrypoint))
            previous = f"u{i}"
        use = usage(2, 100 if i == 0 else 10, 1000 * scale if i == 0 else 1000 * scale + 50 * i, 20 + i)
        tool = f"tool_{i}"
        records.append(dict(assistant(f"a{i}", previous, f"msg_{i}", 1 + i, [tool_use(tool, "Bash")], use,
                                      model=model, session=session), entrypoint=entrypoint))
        records.append(dict(tool_result(f"r{i}", f"a{i}", 1.5 + i, tool, error=False, session=session),
                            entrypoint=entrypoint))
        previous = f"r{i}"
    # re-stamp: the day and the wall-clock span
    for index, record in enumerate(records):
        seconds = (span * index / max(len(records) - 1, 1)) if span else index
        record["timestamp"] = _stamp(day, seconds)
    path = directory / f"{session}.jsonl"
    write_jsonl(path, records)
    if subagent_calls:
        sub = []
        for k in range(subagent_calls):
            sub.append(dict(assistant(f"s{k}", None, f"msg_sub{k}", 1 + k, [{"type": "text", "text": "ok"}],
                                      usage(5, 0, 20000, 30), model="synthetic-model-b", sidechain=True,
                                      agent="agentZ", session=session),
                            entrypoint=entrypoint, timestamp=_stamp(day, 1 + k)))
        write_jsonl(directory / session / "subagents" / "agent-Z.jsonl", sub)
    return path


def zero_call_file(directory, n, day=3):
    """A session that never called a model: one user record only."""
    session = f"00000000-0000-0000-1111-{n:012d}"
    write_jsonl(directory / f"{session}.jsonl",
                [dict(user_prompt("u0", 0, text="hello", session=session), timestamp=_stamp(day, 0))])


def set_mtime(path, day):
    stamp = datetime(2026, 1, day, 12, tzinfo=timezone.utc).timestamp()
    os.utime(path, (stamp, stamp))


def mix_cohorts(root, *, flipped=True):
    """Baseline: nine cheap-start 'cli' and three dear-start 'ide' runs. Candidate: the mix reversed (or equal).

    Within an entry point nothing changes, but the overall first-call median drops a lot when flipped.
    """
    base, cand = root / "base", root / "cand"
    counter = 0
    for side, (n_cli, n_ide) in ((base, (3, 9)), (cand, (9, 3) if flipped else (3, 9))):
        for _ in range(n_cli):
            counter += 1
            session_file(side, counter, scale=1, entrypoint="cli")
        for _ in range(n_ide):
            counter += 1
            session_file(side, counter, scale=10, entrypoint="ide")
    return base, cand


def mix_shift_result(root, flipped=True):
    """A real comparison result (via the CLI path) that carries a MIX_SHIFT finding when ``flipped``."""
    from agentcostwitness.cli import main
    base, cand = mix_cohorts(root, flipped=flipped)
    out = root / "mix-out"
    main(["compare", "--baseline", str(base), "--candidate", str(cand), "--out", str(out)])
    return json.loads((out / "result.json").read_text(encoding="utf-8"))
