# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Python API: wrap any block of code between two snapshots.

    import statewitness

    with statewitness.watch("refund.yaml") as run:
        reply = my_agent.handle("refund order 1001")
        run.claim(success=reply.ok)

    run.result.assert_verified()
"""
from __future__ import annotations

from pathlib import Path as FsPath
from typing import Any, Optional

from .probes import ProbeError, take_snapshot
from .runner import call_log_path, judge
from .spec import Spec, build_spec, load_spec
from .verdict import Result, unverifiable


class Watch:
    """Context manager that snapshots state on entry and judges on exit."""

    def __init__(self, spec: Any, root: Any = None, calls: Optional[str] = None):
        if isinstance(spec, Spec):
            self.spec = spec
        elif isinstance(spec, dict):
            self.spec = build_spec(spec, root=FsPath(root) if root else None)
        else:
            self.spec = load_spec(spec, root=root)
        self._calls = calls
        self._claimed: Optional[bool] = None
        self._answered = False
        self._detail = ""
        self._before = None
        self._error: Optional[str] = None
        self.result: Optional[Result] = None

    def claim(self, success: Optional[bool], detail: str = "") -> None:
        """Record what the agent said about its own run.

        ``True`` is a success claim, ``False`` a failure claim, and ``None`` says the run
        gave no answer (verdict NO_CLAIM, exit code 4): use it when the agent timed out or
        printed neither a success nor a failure marker.
        """
        if success is not None and not isinstance(success, bool):
            raise TypeError(
                f"claim(success=...) needs True, False or None, got {success!r}. "
                "A text such as 'false' would otherwise count as success."
            )
        self._claimed = success
        self._answered = True
        self._detail = detail or (
            "the run gave no answer" if success is None else "agent reported success" if success else "agent reported failure"
        )

    def __enter__(self) -> "Watch":
        log = call_log_path(self.spec, self._calls)
        if log is not None and log.exists():
            log.unlink()
        try:
            self._before = take_snapshot(self.spec)
        except ProbeError as exc:
            self._error = f"before snapshot failed: {exc}"
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        if self._error:
            self.result = unverifiable(self.spec.name, self._error)
            return False
        if exc_type is not None:
            claimed, detail = False, f"raised {exc_type.__name__}: {exc}"
        elif not self._answered:
            claimed, detail = True, "block finished without an error"
        else:
            claimed, detail = self._claimed, self._detail
        self.result = judge(self.spec, self._before, claimed, detail, call_log_path(self.spec, self._calls))
        return False


def watch(spec: Any, root: Any = None, calls: Optional[str] = None) -> Watch:
    """Watch the state named in ``spec`` around a ``with`` block.

    ``spec`` is a path to a spec file, a dict with the same shape, or a Spec.
    If the block raises, the run counts as a claimed failure and the exception
    still propagates. If ``claim()`` is never called, finishing the block
    without an error counts as a claimed success. ``claim(None)`` records that
    the run gave no answer.
    """
    return Watch(spec, root=root, calls=calls)
