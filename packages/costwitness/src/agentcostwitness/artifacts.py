# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Write only the two documented report artifacts, with atomic file replacement."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from .model import InputError
from .report import render_html


def write_reports(result: dict[str, Any], out: Path, *, overwrite: bool = False) -> None:
    targets = {"result.json": (json.dumps(result, indent=2, ensure_ascii=True, allow_nan=False) + "\n").encode("utf-8"),
               "report.html": render_html(result).encode("utf-8")}
    temporary: list[tuple[Path, Path]] = []
    try:
        out.mkdir(parents=True, exist_ok=True)
        if any((out / name).is_symlink() for name in targets):
            raise InputError("Refusing to replace a symbolic link with a report.")
        if not overwrite and any((out / name).exists() for name in targets):
            raise InputError("Report files already exist; choose a new output directory or use --overwrite.")
        for name, content in targets.items():
            with tempfile.NamedTemporaryFile(prefix=".agentcostwitness-", dir=out, delete=False) as stream:
                temporary.append((Path(stream.name), out / name))
                stream.write(content)
            # Both artifacts are rendered and staged before either is replaced.
        for source, destination in temporary:
            os.replace(source, destination)
    except OSError:
        raise InputError("Cannot write report files to the requested output directory.") from None
    finally:
        for source, _ in temporary:
            try:
                source.unlink(missing_ok=True)
            except OSError:
                pass

