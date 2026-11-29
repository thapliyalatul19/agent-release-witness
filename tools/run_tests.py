# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Run every test suite in the repository, one tool at a time.

    python tools/run_tests.py            # all suites
    python tools/run_tests.py gatewitness
    python tools/run_tests.py --installed   # test the installed package, not the source folders

Each tool keeps its own tests folder, and several folders use the same file
names, so one pytest process per tool keeps them apart.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SUITES = {"arw": REPO}
SUITES.update({p.name: p for p in sorted((REPO / "packages").iterdir()) if (p / "tests").is_dir()})


def main(argv: list) -> int:
    # A failing test can print characters the console code page lacks; never crash on them.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    installed = "--installed" in argv
    wanted = [a for a in argv if a != "--installed"] or list(SUITES)
    src = [REPO / "src"] + [p / "src" for p in sorted((REPO / "packages").iterdir())]
    env = dict(os.environ)
    if installed:
        env.pop("PYTHONPATH", None)
    else:
        env["PYTHONPATH"] = os.pathsep.join(str(p) for p in src)
    env.pop("GITHUB_STEP_SUMMARY", None)
    failed = []
    rows = []
    for name in wanted:
        root = SUITES[name]
        cmd = [sys.executable, "-m", "pytest", "tests", "-q", "-o", "addopts=", "-p", "no:cacheprovider",
               "--rootdir", str(root)]
        done = subprocess.run(cmd, cwd=root, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
        tail = [line for line in done.stdout.strip().splitlines() if line.strip()]
        last = tail[-1] if tail else "(no output)"
        last = re.sub(r"\x1b\[[0-9;]*m", "", last).strip("= ")
        rows.append((name, done.returncode, last))
        if done.returncode != 0:
            failed.append(name)
            print(f"--- {name}: pytest exit {done.returncode}")
            print("\n".join(tail[-40:]))
            if done.stderr.strip():
                print(done.stderr.strip()[-2000:])
    print()
    for name, code, last in rows:
        print(f"{'ok  ' if code == 0 else 'FAIL'} {name:20} {last}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
