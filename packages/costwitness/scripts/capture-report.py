#!/usr/bin/env python3
# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Capture the actual example HTML using a locally installed Edge/Chrome.

This script is supplied for the pending release screenshot check. It was not
run successfully in the build environment. It starts a temporary browser profile
and does not use a server, data URL, live user session, or external assets.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


def browser_path(explicit: str | None) -> str | None:
    if explicit:
        return explicit if Path(explicit).is_file() else shutil.which(explicit)
    for name in ("msedge", "google-chrome", "chromium", "chromium-browser"):
        found = shutil.which(name)
        if found:
            return found
    if os.name == "nt":
        for variable in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA"):
            folder = os.environ.get(variable)
            if folder:
                for relative in ("Microsoft/Edge/Application/msedge.exe", "Google/Chrome/Application/chrome.exe"):
                    candidate = Path(folder) / relative
                    if candidate.is_file():
                        return str(candidate)
    return None


def no_space_path(folder: Path) -> Path:
    if " " not in str(folder):
        return folder
    if os.name == "nt":
        import ctypes
        buffer = ctypes.create_unicode_buffer(32768)
        length = ctypes.windll.kernel32.GetShortPathNameW(str(folder), buffer, len(buffer))
        if 0 < length < len(buffer) and " " not in buffer.value:
            return Path(buffer.value)
    raise ValueError("Use --temporary-directory with a writable path that has no spaces.")


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", help="Edge/Chrome executable path or command.")
    parser.add_argument("--html", type=Path, default=root / "examples/demo/regressed/report.html")
    parser.add_argument("--out", type=Path, default=root / "docs/report.png")
    parser.add_argument("--temporary-directory", type=Path, help="Existing writable directory without spaces.")
    args = parser.parse_args()
    browser = browser_path(args.browser)
    if not browser:
        print("No supported browser found; supply --browser.", file=sys.stderr)
        return 2
    if not args.html.is_file() or args.out.exists():
        print("The HTML must exist and the screenshot output must be new.", file=sys.stderr)
        return 2
    try:
        with tempfile.TemporaryDirectory(prefix="acw-shot-", dir=args.temporary_directory) as temporary:
            folder = Path(temporary)
            safe = no_space_path(folder)
            screenshot = safe / "report.png"
            command = [browser, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
                       "--hide-scrollbars", "--window-size=1440,1100", "--virtual-time-budget=1000",
                       f"--user-data-dir={safe / 'profile'}", f"--screenshot={screenshot}", args.html.resolve().as_uri()]
            completed = subprocess.run(command, capture_output=True, timeout=45, check=False)
            if completed.returncode or not screenshot.is_file() or screenshot.read_bytes()[:8] != b"\x89PNG\r\n\x1a\n":
                print("The browser did not produce a valid screenshot; no screenshot was delivered.", file=sys.stderr)
                return 1
            args.out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(screenshot, args.out)
        print("Captured the actual HTML report. Review the PNG before adding it to the README.")
        return 0
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        print(str(exc) if isinstance(exc, ValueError) else "Local screenshot capture failed.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

