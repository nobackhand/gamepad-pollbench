"""Was this PC too busy to measure fairly?

A thread at the same priority as the report reader sleeps for 2 ms, over and
over, and notes how late each wake-up is. If Windows can't wake this thread on
time, it could not have woken the reader on time either. A lot of lateness
therefore marks the run as "PC too busy", and PollBench then gives no opinion
about ports or cables.

This describes the quality of a run. It does not prove what caused any single
gap.
"""

from __future__ import annotations

import threading
import time
from collections import deque

TICK_S = 0.002              # sleep per tick
STALL_NS = 1_500_000        # waking more than 1.5 ms late counts as a stall
WINDOW_PAD_NS = 1_000_000   # tolerance when matching gaps with stalls
MAX_STALLS = 4096


class Canary(threading.Thread):
    def __init__(self) -> None:
        super().__init__(daemon=True, name="pollbench-canary")
        self.stalls: deque[tuple[int, int]] = deque(maxlen=MAX_STALLS)  # (start, end) ns
        self.overflowed = False  # some stalls were forgotten
        self._halt = threading.Event()
        self._started_ns = 0
        self._ended_ns = 0
        self._stalled_ns = 0
        self._lock = threading.Lock()

    def stop(self) -> None:
        # Remember when: the share of stalled time must not shrink while the
        # rest of the program shuts down.
        if not self._ended_ns:
            self._ended_ns = time.perf_counter_ns()
        self._halt.set()

    def run(self) -> None:
        from .reader import boost_priority

        boost_priority()
        pc = time.perf_counter_ns
        self._started_ns = pc()
        expected_ns = int(TICK_S * 1e9)
        while not self._halt.is_set():
            t0 = pc()
            time.sleep(TICK_S)
            t1 = pc()
            late = (t1 - t0) - expected_ns
            if late > STALL_NS:
                with self._lock:
                    if len(self.stalls) == MAX_STALLS:
                        self.overflowed = True
                    self.stalls.append((t0 + expected_ns, t1))
                    self._stalled_ns += late

    def stall_pct(self) -> float:
        """Percent of the run spent in stalls."""
        if not self._started_ns:
            return 0.0
        elapsed = (self._ended_ns or time.perf_counter_ns()) - self._started_ns
        if elapsed <= 0:
            return 0.0
        with self._lock:
            return min(100.0, 100.0 * self._stalled_ns / elapsed)

    def overlap_count(self, gap_windows: list[tuple[int, int]]) -> int:
        """How many gaps (start_ns, end_ns) touch a recorded stall."""
        with self._lock:
            stalls = list(self.stalls)
        if not stalls or not gap_windows:
            return 0
        n = 0
        for g0, g1 in gap_windows:
            lo, hi = g0 - WINDOW_PAD_NS, g1 + WINDOW_PAD_NS
            if any(s1 >= lo and s0 <= hi for s0, s1 in stalls):
                n += 1
        return n

    def apply_to(self, snap) -> None:
        """Fill in what a Snapshot says about this PC."""
        snap.host_stall_pct = self.stall_pct()
        snap.host_overlap = self.overlap_count(snap.gap_windows)
        if self.overflowed:
            # Stalls were forgotten, so the matching is incomplete: treat the
            # run as disturbed rather than risk blaming a good cable.
            snap.host_stall_pct = max(snap.host_stall_pct, 100.0)
