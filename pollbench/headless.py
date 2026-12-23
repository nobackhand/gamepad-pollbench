"""Measuring without a live screen: --json and the loadtest.

With --json exactly one JSON object goes to stdout, for errors too
({"schema": 1, "error": ...}).

Exit codes: 0 holding, 3 not_holding, 4 unstable, 5 contaminated,
6 insufficient, 2 error, 130 stopped with Ctrl+C.
"""

from __future__ import annotations

import json
import sys
import time
from dataclasses import asdict
from datetime import datetime

from . import __version__
from .canary import Canary
from .stats import (
    BUSY_PCT,
    HOLDING_RATIO,
    TIGHT_JITTER,
    TIGHT_P999,
    Engine,
    Snapshot,
    verdict_full,
)
from .system import PollBenchError, tidy_path

EXIT_CODES = {
    "holding": 0,
    "not_holding": 3,
    "unstable": 4,
    "contaminated": 5,
    "insufficient": 6,
}

OPEN_TIMEOUT_S = 10.0


def emit_error(msg: str) -> int:
    print(json.dumps({"schema": 1, "pollbench": __version__, "error": msg}))
    return 2


class Countdown:
    """--duration, counted from the moment the device is open.

    Starting the reading process takes a moment, and a short run would
    otherwise be over before it began.
    """

    def __init__(self, duration: float | None) -> None:
        self.duration = duration
        self._latest_start = time.perf_counter() + OPEN_TIMEOUT_S
        self._end: float | None = None

    def over(self, status: str) -> bool:
        if self.duration is None:
            return False
        now = time.perf_counter()
        if self._end is None and (status != "starting" or now > self._latest_start):
            self._end = now + self.duration
        return self._end is not None and now >= self._end


def take_all(queue) -> list:
    """Everything that is waiting in a source's queue."""
    out = []
    while True:
        try:
            out.append(queue.popleft())
        except IndexError:
            return out


def snapshot_dict(snap: Snapshot) -> dict:
    d = asdict(snap)
    del d["window_intervals"], d["gap_windows"]
    return d


def measure_once(source, duration: float, window: int) -> tuple[Snapshot, Engine]:
    """Measure for `duration` seconds. Raises PollBenchError if that can't work."""
    # Python's default lets one thread hold up another for 5 ms.
    sys.setswitchinterval(0.0002)
    engine = Engine(window=window)
    canary = Canary()
    canary.start()
    try:
        source.start()
        countdown = Countdown(duration)
        while not countdown.over(source.status):
            engine.feed(take_all(source.queue))
            if source.status == "error":
                raise PollBenchError(source.status_detail)
            time.sleep(0.05)
        engine.feed(take_all(source.queue))
    finally:
        canary.stop()
        source.stop()
    snap = engine.snapshot(whole_run=True)
    canary.apply_to(snap)
    return snap, engine


def run_headless(source, expect: int | None, duration: float,
                 window: int, session_name: str | None = None) -> int:
    started = datetime.now().isoformat(timespec="seconds")
    try:
        snap, engine = measure_once(source, duration, window)
        style, text, code = verdict_full(snap, expect, source.kind)
        saved_to = None
        if session_name and snap.n_total:
            from . import sessions
            saved_to = tidy_path(sessions.save_session(
                session_name, snap, engine.all_intervals, source.device_label,
                expect, source.kind))
    except KeyboardInterrupt:
        emit_error("stopped with Ctrl+C")
        return 130
    except PollBenchError as e:
        return emit_error(str(e))
    except Exception as e:  # stdout stays one JSON object, whatever happens
        return emit_error(f"{type(e).__name__}: {e}")

    print(json.dumps({
        "schema": 1,
        "pollbench": __version__,
        "started": started,
        "device": source.device_label,
        "expect_hz": expect,
        "duration_s": round(snap.measured_s, 2),
        "verdict": {"code": code, "style": style, "text": text},
        "contaminated": code == "contaminated",
        "deviation_pct": (
            round(100.0 * (snap.median_hz - expect) / expect, 2)
            if expect and snap.n_window else None
        ),
        "thresholds": {
            "holding_min_ratio": HOLDING_RATIO,
            "tight_jitter_ratio": TIGHT_JITTER,
            "tight_p999_ratio": TIGHT_P999,
            "gap_ns": round(snap.gap_threshold_ms * 1e6),
            "host_stall_contamination_pct": BUSY_PCT,
        },
        "device_status": source.status,
        "hint": source.status_detail or None,
        "summary": snapshot_dict(snap),
        "session_saved": saved_to,
    }))
    return EXIT_CODES[code]
