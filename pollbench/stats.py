"""The numbers and the verdict.

Everything is computed from the time between two reports, in nanoseconds. The
rate is based on the median, so a few odd values can't move it. The first half
second is thrown away because reports queue up while a device is being opened.
"""

from __future__ import annotations

from array import array
from collections import deque
from dataclasses import dataclass, field

from .devtrack import DeviceTrack

STANDARD_RATES = [125, 250, 500, 1000, 2000, 4000, 8000]

WARMUP_NS = 500_000_000  # skip the first 0.5 s
WARMUP_MIN_REPORTS = 32  # and at least this many reports

MIN_INTERVALS = 200      # no verdict with fewer

# Reading one report in Python takes some time itself. Intervals below this are
# not a rate; they are waiting reports being picked up one after another.
FLOOR_US = 25.0

SPIKE_FACTOR = 3.0       # more than 3x the median: a spike
GAP_MIN_NS = 2_000_000   # a long gap is more than 2 ms ...
GAP_FACTOR = 1.9         # ... and nearly two normal intervals (matters at 250 Hz)
QUIET_NS = 1_500_000_000  # this long without a report: it stopped, that's no gap

WHOLE_RUN_MAX = 3_000_000  # about 6 minutes at 8,000 Hz; more takes long to sort

HOLDING_RATIO = 0.85     # at least this share of the expected rate
TIGHT_JITTER = 0.25      # jitter below this share of the interval ...
TIGHT_P999 = 1.8         # ... 99.9 % within this many intervals ...
TIGHT_GAPS_PER_MIN = 6   # ... and fewer long gaps than this: "steady"
BUSY_PCT = 1.0           # PC stalled for more than this share: no fair result


def percentile(sorted_vals, p: float) -> float:
    """Percentile of a sorted list, interpolated."""
    n = len(sorted_vals)
    if n == 0:
        return 0.0
    if n == 1:
        return float(sorted_vals[0])
    k = (n - 1) * p / 100.0
    lo = int(k)
    hi = min(lo + 1, n - 1)
    frac = k - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def nearest_standard_rate(hz: float) -> int | None:
    """The usual USB rate within 15 % of hz, or None."""
    if hz <= 0:
        return None
    best = min(STANDARD_RATES, key=lambda r: abs(r - hz) / r)
    return best if abs(best - hz) / best <= 0.15 else None


def fmt_us(us: float) -> str:
    """125 µs, 4.00 ms: whichever is easier to read."""
    return f"{us:,.0f} µs" if us < 999.5 else f"{us / 1000:,.2f} ms"


@dataclass
class Snapshot:
    n_window: int = 0               # intervals behind the percentiles
    n_total: int = 0                # intervals measured
    n_warmup_discarded: int = 0
    measured_s: float = 0.0         # time covered; pauses and outages excluded
    median_hz: float = 0.0
    mean_hz: float = 0.0
    median_us: float = 0.0
    mean_us: float = 0.0
    p5_us: float = 0.0
    p95_us: float = 0.0
    p999_us: float = 0.0
    jitter_us: float = 0.0          # (p95 - p5) / 2
    max_gap_ms: float = 0.0         # longest interval of the whole run
    spikes: int = 0                 # intervals > 3x median
    big_gaps: int = 0               # intervals above gap_threshold_ms
    gap_threshold_ms: float = GAP_MIN_NS / 1e6
    quiet_periods: int = 0          # reports stopped for 1.5 s or longer
    nominal: int | None = None      # nearest usual USB rate
    floor_us: float = FLOOR_US
    at_floor: bool = False
    window_intervals: list[int] = field(default_factory=list)  # sorted, ns
    gaps_buffered: int = 0          # gaps followed by waiting reports
    gap_windows: list[tuple[int, int]] = field(default_factory=list)  # (start, end) ns
    host_stall_pct: float = 0.0     # filled in by the canary
    host_overlap: int = 0           # gaps during a PC stall
    dev_state: str = "off"          # off | validating | active | disabled
    dev_checked: int = 0            # reports checked with the controller's counter
    dev_missed: int = 0             # of those, known to be lost
    dev_jumps: int = 0              # counter jumps: lost, amount unknown
    dev_line: str = ""              # the same in words

    @property
    def dev_clean(self) -> bool:
        return self.dev_state == "active" and not self.dev_missed and not self.dev_jumps

    @property
    def dev_lost(self) -> bool:
        return self.dev_state == "active" and not self.dev_clean


class Engine:
    """Feed it arrival times in ns, ask it for a Snapshot."""

    def __init__(self, window: int = 16384, retain_intervals: bool = True) -> None:
        self.window: deque[int] = deque(maxlen=window)
        self.all_intervals = array("q")  # the whole run, for saving
        # A play session can last hours, and at 8,000 Hz every interval would
        # need about 230 MB per hour. Without them only the CSV is lost.
        self.retain_intervals = retain_intervals
        self.reset()

    def reset(self) -> None:
        self.dev = DeviceTrack()
        self.window.clear()
        del self.all_intervals[:]
        self._warmup: deque[int] = deque(maxlen=512)
        self._prev: int | None = None
        self._first: int | None = None
        self._raw_count = 0
        self._measured_ns = 0
        self._median_ns = 0.0  # refreshed now and then
        self._open_gap: list[int] | None = None  # [intervals left to watch, short ones]
        self.n_warmup_discarded = 0
        self.n_total = 0
        self.spikes = 0
        self.big_gaps = 0
        self.max_gap_ns = 0
        self.gaps_buffered = 0
        self.quiet_periods = 0
        self.gap_events: deque[tuple[int, int]] = deque(maxlen=512)  # (start, end) ns

    @property
    def gap_threshold_ns(self) -> float:
        return max(GAP_MIN_NS, GAP_FACTOR * self._median_ns)

    def break_continuity(self) -> None:
        """After a pause: neither the pause nor the skipped reports count."""
        self._prev = None
        self.dev.break_chain()

    def feed(self, timestamps: list) -> list[tuple[int, int]]:
        """Take in arrival times. Returns the long gaps (start, end) among them."""
        gaps: list[tuple[int, int]] = []
        for item in timestamps:
            if item is None:  # the reader lost touch with the controller
                self._prev = None
                self.dev.reset_continuity()
                continue
            ts = item[0] if type(item) is tuple else item
            prev = self._prev
            quiet = prev is not None and ts - prev >= QUIET_NS
            if quiet:
                self.break_continuity()
                self.quiet_periods += 1
            if type(item) is tuple:  # (ns, counter, clock)
                self.dev.add(item[1], item[2])
            self._raw_count += 1
            if self._first is None:
                self._first = ts
            self._prev = ts
            if prev is None or quiet:
                continue
            dt = ts - prev
            if dt <= 0:
                continue
            if (ts - self._first) < WARMUP_NS or self._raw_count < WARMUP_MIN_REPORTS:
                self.n_warmup_discarded += 1
                self._warmup.append(dt)
                continue
            if self._median_ns == 0 and self._warmup:
                self._median_ns = percentile(sorted(self._warmup), 50)
            self.window.append(dt)
            if self.retain_intervals:
                self.all_intervals.append(dt)
            self.n_total += 1
            self._measured_ns += dt
            if self.n_total % 256 == 0:
                self._median_ns = percentile(sorted(self.window), 50)
            if dt > self.max_gap_ns:
                self.max_gap_ns = dt
            if dt > self.gap_threshold_ns:
                self.big_gaps += 1
                gap = (prev, ts)
                gaps.append(gap)
                self.gap_events.append(gap)
                self._open_gap = [8, 0]
            elif self._open_gap is not None:
                # Very short intervals right after a gap are reports that had
                # been waiting: they arrived in time and were read late.
                if dt < FLOOR_US * 1000:
                    self._open_gap[1] += 1
                self._open_gap[0] -= 1
                if self._open_gap[1] >= 2:
                    self.gaps_buffered += 1
                    self._open_gap = None
                elif self._open_gap[0] <= 0:
                    self._open_gap = None
            if dt > SPIKE_FACTOR * self._median_ns > 0:
                self.spikes += 1
        return gaps

    def snapshot(self, whole_run: bool = False) -> Snapshot:
        """The numbers so far. The percentiles cover the most recent reports, or
        with whole_run everything that was kept (up to WHOLE_RUN_MAX)."""
        s = Snapshot()
        s.n_total = self.n_total
        s.n_warmup_discarded = self.n_warmup_discarded
        s.measured_s = self._measured_ns / 1e9
        s.spikes = self.spikes
        s.big_gaps = self.big_gaps
        s.max_gap_ms = self.max_gap_ns / 1e6
        s.quiet_periods = self.quiet_periods
        s.gaps_buffered = self.gaps_buffered
        s.gap_windows = list(self.gap_events)
        s.dev_state = self.dev.reported_state
        s.dev_checked = self.dev.checked
        s.dev_missed = self.dev.missed
        s.dev_jumps = self.dev.jumps
        s.dev_line = self.dev.summary_line()
        whole_run = whole_run and self.retain_intervals
        vals = sorted(self.all_intervals[-WHOLE_RUN_MAX:] if whole_run else self.window)
        s.n_window = len(vals)
        s.window_intervals = vals
        if not vals:
            return s
        med_ns = percentile(vals, 50)
        mean_ns = sum(vals) / len(vals)
        s.median_us = med_ns / 1e3
        s.mean_us = mean_ns / 1e3
        s.median_hz = 1e9 / med_ns
        s.mean_hz = 1e9 / mean_ns
        s.p5_us = percentile(vals, 5) / 1e3
        s.p95_us = percentile(vals, 95) / 1e3
        s.p999_us = percentile(vals, 99.9) / 1e3
        s.jitter_us = (s.p95_us - s.p5_us) / 2.0
        s.gap_threshold_ms = self.gap_threshold_ns / 1e6
        s.nominal = nearest_standard_rate(s.median_hz)
        s.at_floor = s.median_us < FLOOR_US * 1.5
        return s


def pc_too_busy(host_stall_pct: float, big_gaps: int, host_overlap: int,
                gaps_buffered: int) -> bool:
    """True if the PC, not the device, probably explains the unevenness."""
    return host_stall_pct > BUSY_PCT or (
        big_gaps >= 5 and max(host_overlap, gaps_buffered) / big_gaps > 0.5
    )


def plural(n: int, word: str) -> str:
    return f"{n:,} {word}" if n == 1 else f"{n:,} {word}s"


def loss_text(missed: int, jumps: int, checked: int) -> str:
    """What the controller's counter says went missing."""
    if missed:
        text = f"{missed:,} of {checked + missed:,} reports never arrived"
        if jumps:
            text += f", and {plural(jumps, 'dropout')} too long to count"
    else:
        text = f"{plural(jumps, 'dropout')} too long to count"
    return text + ", going by the controller's own counter"


ADVICE = {
    "controller": "Try a port directly on the PC instead of a hub, and another cable.",
    "bluetooth": "This is Bluetooth: distance and other radios matter. Try a USB cable.",
    "mouse": "Keep the mouse moving the whole time. If it stays like this, try "
             "another port and no hub.",
}


def verdict(s: Snapshot, expect: int | None, kind: str = "controller") -> tuple[str, str]:
    """(style, sentence for people)."""
    style, text, _ = verdict_full(s, expect, kind)
    return style, text


def verdict_full(s: Snapshot, expect: int | None,
                 kind: str = "controller") -> tuple[str, str, str]:
    """(style, sentence for people, code for scripts).

    Codes: holding | not_holding | unstable | contaminated | insufficient.
    """
    style, text, code = _judge(s, expect, kind)
    if s.quiet_periods and code != "insufficient":
        text += (f" Reports stopped {plural(s.quiet_periods, 'time')} for 1.5 s or "
                 "longer; that time is not counted.")
    return style, text, code


def _judge(s: Snapshot, expect: int | None, kind: str) -> tuple[str, str, str]:
    if s.n_window < MIN_INTERVALS:
        return "yellow", (
            f"NOT ENOUGH DATA YET: {s.n_window} of the {MIN_INTERVALS} reports needed."
        ), "insufficient"
    if s.at_floor:
        return "yellow", (
            f"TOO FAST TO MEASURE: at least {s.median_hz:,.0f} Hz. PollBench can't "
            "time reports that come this close together."
        ), "insufficient"

    hz = s.median_hz
    target = expect or s.nominal
    busy = pc_too_busy(s.host_stall_pct, s.big_gaps, s.host_overlap, s.gaps_buffered)
    gaps = f"{plural(s.big_gaps, 'gap')} over {s.gap_threshold_ms:.1f} ms"
    if kind == "selftest":
        return _judge_selftest(s, target, busy, gaps)
    advice = ADVICE[kind]

    if s.dev_lost:
        lost = loss_text(s.dev_missed, s.dev_jumps, s.dev_checked)
        if busy:
            return "yellow", (
                f"PC TOO BUSY FOR A FAIR RESULT: {lost}. PollBench wasn't always "
                "woken in time, and that loses reports too. Close heavy programs "
                "and measure again."
            ), "contaminated"
        return "red", (
            f"REPORTS ARE GETTING LOST: {lost}. PollBench itself kept up. {advice}"
        ), "not_holding"

    if target is None:
        hint = ("Mice only report while they move, so keep it moving."
                if kind == "mouse" else
                "Many controllers only send when something changes: keep a stick "
                "moving in slow circles.")
        return "yellow", (
            f"NO CLEAR RATE: about {hz:,.0f} Hz, which is not a usual rate. {hint}"
        ), "unstable"

    head = (f"HOLDING {target:,} Hz" if expect else f"STEADY AT {target:,} Hz")
    if hz < target * HOLDING_RATIO:
        runs = f"it runs at about {s.nominal or round(hz):,} Hz"
        if s.dev_clean:
            runs += ", and no reports are getting lost"
        fix = ("Check the rate setting of the mouse first."
               if kind == "mouse" else
               "Check the controller's rate setting first. " + advice)
        return "red", f"NOT HOLDING {target:,} Hz: {runs}. {fix}", "not_holding"

    interval_us = 1e6 / target
    tight = (
        s.jitter_us < TIGHT_JITTER * interval_us
        and s.p999_us < TIGHT_P999 * interval_us
        and s.big_gaps / max(s.measured_s / 60.0, 1e-9) < TIGHT_GAPS_PER_MIN
    )
    if tight:
        text = (f"{head}: a new report every {fmt_us(s.median_us)}, give or take "
                f"{fmt_us(s.jitter_us)}.")
        if s.dev_clean and s.dev_checked:
            text += f" None of {s.dev_checked:,} checked reports went missing."
        return "green", text, "holding"
    if s.dev_clean and s.dev_checked and s.mean_hz >= target * HOLDING_RATIO:
        uneven = gaps if s.big_gaps else f"some after {fmt_us(s.p999_us)}"
        return "green", (
            f"{head}: none of {s.dev_checked:,} checked reports went missing. They "
            f"arrived a bit unevenly ({uneven}); most likely this PC was busy for "
            "a moment."
        ), "holding"
    if busy:
        return "yellow", (
            f"PC TOO BUSY FOR A FAIR RESULT: about {target:,} Hz with {gaps}, but "
            f"this PC was held up at the same time. That says nothing about "
            f"the {'mouse' if kind == 'mouse' else 'controller'} or the cable. "
            "Close heavy programs and measure again."
        ), "contaminated"
    text = f"UNEVEN: about {target:,} Hz, but "
    if s.big_gaps:
        text += f"with {gaps} (longest {s.max_gap_ms:.1f} ms)."
    else:
        text += (f"reports come {fmt_us(s.jitter_us)} early or late, and the slowest "
                 f"after {fmt_us(s.p999_us)} or more.")
    if kind != "mouse" and s.dev_state != "active":
        text += (" If this controller only sends when something changes, keep a stick "
                 "moving in circles and measure again.")
    return "yellow", f"{text} {advice}", "unstable"


def _judge_selftest(s: Snapshot, target: int, busy: bool, gaps: str) -> tuple[str, str, str]:
    if s.median_hz < target * 0.95:
        return "red", (
            f"TOO SLOW: this PC only managed about {s.median_hz:,.0f} of {target:,} Hz "
            "in the test. A real measurement at this rate won't be reliable here."
        ), "not_holding"
    if s.p999_us < TIGHT_P999 * 1e6 / target and not busy:
        return "green", (
            f"PASSED: PollBench can time {target:,} Hz on this PC. This tests the PC "
            "and PollBench, not your controller."
        ), "holding"
    return "yellow", (
        f"PASSED, WITH HICCUPS: {target:,} Hz overall, but some reports were timed late "
        f"(99.9 % within {fmt_us(s.p999_us)}, {gaps}). Expect the same in a real "
        "measurement. Closing heavy programs may help."
    ), "contaminated" if busy else "unstable"
