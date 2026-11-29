# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Estate-wide quiet time: spans in which no scanned session recorded anything.

A laptop that sleeps with a session open turns one tool call into a 146-hour call. This module finds the
spans in which *no* transcript file of the scan has any record, so durations can be reported raw and with
that time removed.

The rule, stated once and used everywhere:

* Every record time of every transcript file that was read is marked in a 10-second bucket.
* A quiet span is the gap between two marked buckets that is at least ``min_gap_minutes`` long
  (default 20). The span runs from the end of the earlier bucket to the start of the later one, so a gap is
  measured to within about 20 seconds.
* ``overlap_s(a, b)`` is how much of the interval a..b lies inside quiet spans. An adjusted duration is
  ``(b - a) - overlap_s(a, b)``.
* A gap of 0 or less minutes turns the rule off: adjusted equals raw.

What the rule cannot tell: a machine that was asleep and a person who walked away look the same, and one
long tool call that recorded nothing for longer than the gap while no other session was active looks like
sleep too. The rule only knows about the files it was given; a folder filtered by project or entry point
hides the activity of the files left out, so quiet time is then overstated.
"""

from __future__ import annotations

from bisect import bisect_right
from typing import Any

BUCKET_S = 10
_PER_DAY = 86400 // BUCKET_S
_MIN_NS = 946_684_800 * 1_000_000_000  # 2000-01-01
_MAX_NS = 4_102_444_800 * 1_000_000_000  # 2100-01-01
DEFAULT_GAP_MINUTES = 20.0


class QuietTime:
    def __init__(self, min_gap_minutes: float = DEFAULT_GAP_MINUTES):
        self.min_gap_s = float(min_gap_minutes) * 60.0
        self._days: dict[int, bytearray] = {}
        self._last_day = -1
        self._last_arr: bytearray | None = None
        self.records = 0
        self.start_ns: list[int] = []
        self.end_ns: list[int] = []
        self.first_ns: int | None = None
        self.last_ns: int | None = None
        self._done = False

    @property
    def enabled(self) -> bool:
        return self.min_gap_s > 0

    def add(self, ns: int) -> None:
        """Mark one record time (Unix nanoseconds)."""
        if ns < _MIN_NS or ns > _MAX_NS:
            return
        self.records += 1
        day, slot = divmod(ns // (BUCKET_S * 1_000_000_000), _PER_DAY)
        if day != self._last_day:
            arr = self._days.get(day)
            if arr is None:
                arr = self._days[day] = bytearray(_PER_DAY)
            self._last_day, self._last_arr = day, arr
        self._last_arr[slot] = 1  # type: ignore[index]

    def finish(self) -> "QuietTime":
        if self._done:
            return self
        self._done = True
        previous: int | None = None
        for day in sorted(self._days):
            arr = self._days[day]
            position = arr.find(1)
            while position >= 0:
                bucket = day * _PER_DAY + position
                if self.first_ns is None:
                    self.first_ns = bucket * BUCKET_S * 1_000_000_000
                self.last_ns = (bucket + 1) * BUCKET_S * 1_000_000_000
                if previous is not None and self.enabled and (bucket - previous - 1) * BUCKET_S >= self.min_gap_s:
                    self.start_ns.append((previous + 1) * BUCKET_S * 1_000_000_000)
                    self.end_ns.append(bucket * BUCKET_S * 1_000_000_000)
                previous = bucket
                position = arr.find(1, position + 1)
        return self

    def overlap_s(self, start_ns: int, end_ns: int) -> float:
        """Seconds of the interval that lie inside quiet spans."""
        if not self.start_ns or end_ns <= start_ns:
            return 0.0
        total = 0
        i = bisect_right(self.end_ns, start_ns)
        while i < len(self.start_ns) and self.start_ns[i] < end_ns:
            total += min(end_ns, self.end_ns[i]) - max(start_ns, self.start_ns[i])
            i += 1
        return total / 1e9

    def adjusted_s(self, start_ns: int, end_ns: int) -> float:
        return max(0.0, (end_ns - start_ns) / 1e9 - self.overlap_s(start_ns, end_ns))

    def describe(self, window_ns: tuple[int | None, int | None] | None = None) -> dict[str, Any]:
        """Totals. With ``window_ns`` (start, end; either may be None) only the part of the record that falls in the
        window is counted, so a long session that began weeks earlier does not stretch the observed time."""
        self.finish()
        lo = self.first_ns
        hi = self.last_ns
        if window_ns is not None and lo is not None and hi is not None:
            if window_ns[0] is not None:
                lo = max(lo, window_ns[0])
            if window_ns[1] is not None:
                hi = min(hi, window_ns[1])
        spans = []
        if lo is not None and hi is not None and hi > lo:
            for start, end in zip(self.start_ns, self.end_ns):
                clipped = min(end, hi) - max(start, lo)
                if clipped > 0:
                    spans.append(clipped / 1e9)
        observed = ((hi - lo) / 1e9) if lo is not None and hi is not None and hi > lo else 0.0
        quiet = sum(spans)
        return {"rule": ("no record from any scanned file for at least %g minutes" % (self.min_gap_s / 60)) if self.enabled
                else "quiet-time removal is off",
                "enabled": self.enabled, "min_gap_minutes": self.min_gap_s / 60 if self.enabled else 0,
                "bucket_seconds": BUCKET_S, "record_times_read": self.records,
                "observed_hours": observed / 3600, "quiet_hours": quiet / 3600,
                "active_hours": (observed - quiet) / 3600, "quiet_share": (quiet / observed) if observed else None,
                "quiet_spans": len(spans), "longest_quiet_hours": (max(spans) / 3600) if spans else 0.0,
                "counted_within": "the selected date window" if window_ns is not None and any(window_ns) else "all record times read"}
