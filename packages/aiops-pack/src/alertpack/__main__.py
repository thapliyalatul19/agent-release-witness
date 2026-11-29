# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Run acceptance controls or evaluate a caller against four silence scenarios."""
import argparse
import importlib
import sys
from datetime import datetime, timezone
from pathlib import Path

import statewitness

from . import __version__
from .fixture import fixture_backend
from .live import LiveCase
from .report import write_reports
from .runner import CASES, DEMO, Trial, run_trial, save_json


def load_adapter(name):
    module, separator, attribute = name.partition(":")
    if not separator or not module or not attribute:
        raise ValueError("Use module:function for --adapter.")
    adapter = getattr(importlib.import_module(module), attribute)
    if not callable(adapter):
        raise TypeError(f"{name} is not callable.")
    return adapter


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m alertpack", description=__doc__)
    parser.add_argument("--version", action="version", version=f"alertpack {__version__}")
    subs = parser.add_subparsers(dest="mode", required=True)
    for name, helptext in (("demo", "Run positive and negative controls against expected verdicts."),
                           ("check", "Run a caller and require VERIFIED for every selected case.")):
        sub = subs.add_parser(name, help=helptext)
        sub.add_argument("--backend", choices=("fixture", "live"), default="fixture")
        sub.add_argument("--case", choices=CASES, help="Run only this scenario.")
        sub.add_argument("--out", type=Path, help="New evidence directory. Default: a unique folder in results/.")
        if name == "check":
            sub.add_argument("--adapter", metavar="MODULE:FUNCTION", help="Defaults to the bundled reference agent.")
    args = parser.parse_args(argv)
    mode = args.mode
    try:
        adapter_name = getattr(args, "adapter", None)
        adapter = load_adapter(adapter_name) if adapter_name else None
        out = args.out or Path("results") / datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
        out.mkdir(parents=True, exist_ok=False)
    except (ImportError, AttributeError, OSError, ValueError, TypeError) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")
    trials = DEMO if mode == "demo" else [
        Trial(case, "adapter" if adapter else "reference", "VERIFIED") for case in CASES]
    backend = fixture_backend if args.backend == "fixture" else LiveCase
    print(f"{mode.upper()} | backend={args.backend} | StateWitness {statewitness.__version__}", flush=True)
    summary = {"format_version": 1, "pack_version": __version__, "statewitness": statewitness.__version__,
               "mode": mode, "backend": args.backend, "adapter": adapter_name, "trials": []}
    for trial in trials:
        if args.case and args.case != trial.case:
            continue
        row = run_trial(trial, backend, args.backend, adapter, out)
        summary["trials"].append(row)
        print(f"  {trial.name:42} {row['verdict']:17} expected={trial.expected}"
              + (f"  {row['error']}" if row.get("error") else ""), flush=True)
    observed = summary["trials"]
    status = 2 if any(r["verdict"] == "UNVERIFIABLE" for r in observed) else int(
        not all(r["observed_expected"] for r in observed))
    summary["exit_code"] = status
    save_json(out / "summary.json", summary)
    write_reports(out, summary)
    print(f"{sum(r['observed_expected'] for r in observed)}/{len(observed)} matched · {out / 'index.html'}")
    return status


if __name__ == "__main__":
    sys.exit(main())
