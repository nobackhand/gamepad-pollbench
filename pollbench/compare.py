"""Comparing two sessions.

- The rate is shown but never decides: both runs normally have the same.
- 5 % and 95 % values count by their distance from the ideal interval. A very
  low 5 % value isn't fast, it means reports were waiting.
- For the slow end, jitter and long gaps, less is better. Small differences
  are a tie, since two runs of the same setup differ too. Gaps and losses are
  per minute because runs differ in length.
- If the PC was too busy during a run, there is no winner.
"""

from __future__ import annotations

from dataclasses import dataclass

from .sessions import summarize
from .stats import MIN_INTERVALS, pc_too_busy

REL_TOLERANCE = 0.05        # less than 5 % apart: a tie in that row
P999_TOLERANCE = 0.10       # one single row has to differ more to decide everything
GAP_RATE_TOLERANCE = 1.0    # less than one gap per minute apart: a tie


@dataclass
class Row:
    label: str
    a: float
    b: float
    fmt: str = "{:,.1f}"
    winner: str | None = None   # "a", "b" or None (tie or not scored)
    scored: bool = True


def _per_min(sess: dict, key: str) -> float:
    dur = sess.get("duration_s") or 0
    return (sess["summary"].get(key) or 0) / (dur / 60.0) if dur > 0 else 0.0


def _busy(sess: dict) -> bool:
    s = sess["summary"]
    return pc_too_busy(s.get("host_stall_pct", 0), s.get("big_gaps", 0),
                       s.get("host_overlap", 0), s.get("gaps_buffered", 0))


def _score_lower(a: float, b: float, tol_rel: float = REL_TOLERANCE,
                 tol_abs: float = 0.0) -> str | None:
    diff = abs(a - b)
    if diff <= tol_abs or diff <= tol_rel * max(abs(a), abs(b), 1e-9):
        return None
    return "a" if a < b else "b"


def _score_closer(a: float, b: float, target: float) -> str | None:
    da, db = abs(a - target), abs(b - target)
    if abs(da - db) <= REL_TOLERANCE * target:
        return None
    return "a" if da < db else "b"


def snapshot_to_session(name: str, snap, device_label: str, expect: int | None) -> dict:
    """A running measurement in the shape of a saved session."""
    return {
        "name": name,
        "expect_hz": expect,
        "duration_s": snap.measured_s,
        "device": device_label,
        "verdict": "",
        "summary": summarize(snap),
    }


def compare_sessions(a: dict, b: dict, live: bool = False) -> tuple[list[Row], str]:
    """Rows for the table and a sentence with the result.

    live: `a` is still running. Its percentiles cover only the last moments
    and those of a saved session the whole run or its end, so they are shown
    but not scored.
    """
    sa, sb = a["summary"], b["summary"]
    rows: list[Row] = []

    def add(label, key, fmt="{:,.1f}", scored=False, winner=None):
        rows.append(Row(label, sa.get(key) or 0, sb.get(key) or 0, fmt,
                        winner if scored else None, scored))

    def lower(key):
        return _score_lower(sa.get(key) or 0, sb.get(key) or 0)

    add("Typical rate (Hz)", "median_hz", "{:,.0f}")
    add("Average rate (Hz)", "mean_hz", "{:,.0f}")

    hz_a = a.get("expect_hz") or sa.get("nominal_hz")
    hz_b = b.get("expect_hz") or sb.get("nominal_hz")
    same_target = bool(hz_a) and hz_a == hz_b
    for label, key in (("5 % arrive within (µs)", "p5_us"),
                       ("95 % arrive within (µs)", "p95_us")):
        scored = same_target and not live
        add(label, key, "{:,.0f}", scored=scored,
            winner=_score_closer(sa.get(key) or 0, sb.get(key) or 0, 1e6 / hz_a)
            if scored else None)
    add("99.9 % arrive within (µs)", "p999_us", "{:,.0f}", scored=not live, winner=lower("p999_us"))
    add("Jitter ± (µs)", "jitter_us", "{:,.0f}", scored=not live, winner=lower("jitter_us"))

    gaps_a, gaps_b = _per_min(a, "big_gaps"), _per_min(b, "big_gaps")
    rows.append(Row("Long gaps per minute", gaps_a, gaps_b,
                    winner=_score_lower(gaps_a, gaps_b, tol_abs=GAP_RATE_TOLERANCE)))
    add("Longest gap (ms)", "max_gap_ms")

    both_counted = sa.get("dev_state") == "active" and sb.get("dev_state") == "active"
    lost_a, lost_b = _per_min(a, "dev_missed"), _per_min(b, "dev_missed")
    lost_winner = None
    if both_counted and lost_a != lost_b:
        lost_winner = "a" if lost_a < lost_b else "b"
    rows.append(Row("Lost reports per minute", lost_a, lost_b,
                    winner=lost_winner, scored=both_counted))
    add("PC held up (% of time)", "host_stall_pct", "{:,.2f}")
    add("Reports measured", "n_intervals", "{:,.0f}")

    return rows, _overall(a, b, live, both_counted, lost_winner)


def _overall(a: dict, b: dict, live: bool, both_counted: bool,
             lost_winner: str | None) -> str:
    sa, sb = a["summary"], b["summary"]
    an, bn = a["name"], b["name"]

    short = [s["name"] for s in (a, b)
             if s["summary"].get("n_intervals", 0) < MIN_INTERVALS]
    if short:
        return f"No winner: too few reports in '{short[0]}'. Measure for longer."

    busy = [s["name"] for s in (a, b) if _busy(s)]
    if busy:
        who = "both runs" if len(busy) == 2 else f"'{busy[0]}'"
        text = (f"No winner: the PC was too busy during {who}, so the difference says "
                "more about the PC than about the port, cable or setting. "
                "Close heavy programs and record again.")
        if both_counted and not any(s.get("dev_missed") or s.get("dev_jumps")
                                    for s in (sa, sb)):
            text += " Good to know: no reports went missing in either run."
        return text

    if lost_winner:
        w, wv, lv = ((an, _per_min(a, "dev_missed"), _per_min(b, "dev_missed"))
                     if lost_winner == "a" else
                     (bn, _per_min(b, "dev_missed"), _per_min(a, "dev_missed")))
        text = (f"'{w}' is better: {wv:,.1f} against {lv:,.1f} lost reports per minute, "
                "going by the controller's own counter.")
        lengths = sorted((a.get("duration_s") or 0, b.get("duration_s") or 0))
        if lengths[1] > 2 * lengths[0]:
            text += " The runs differ a lot in length; repeat them equally long to be sure."
        return text

    nom_a, nom_b = sa.get("nominal_hz"), sb.get("nominal_hz")
    if nom_a and nom_b and nom_a != nom_b:
        fast = an if nom_a > nom_b else bn
        return (f"These ran at different rates, {nom_a:,} and {nom_b:,} Hz, so their "
                f"smoothness can't be compared fairly. '{fast}' is the faster one.")

    gaps_a, gaps_b = _per_min(a, "big_gaps"), _per_min(b, "big_gaps")
    gap_winner = _score_lower(gaps_a, gaps_b, tol_abs=GAP_RATE_TOLERANCE)
    if gap_winner:
        w = an if gap_winner == "a" else bn
        return (f"'{w}' is better: {min(gaps_a, gaps_b):.1f} against "
                f"{max(gaps_a, gaps_b):.1f} long gaps per minute.")
    if live:
        return ("About equally many long gaps so far. For a full comparison, record "
                "this setup too and use 'pollbench diff'.")
    pa, pb = sa.get("p999_us") or 0, sb.get("p999_us") or 0
    slow_winner = _score_lower(pa, pb, tol_rel=P999_TOLERANCE)
    if slow_winner:
        w = an if slow_winner == "a" else bn
        return (f"'{w}' is slightly better: its slowest reports take less time "
                f"(99.9 % within {min(pa, pb):,.0f} µs against {max(pa, pb):,.0f} µs). "
                "Long gaps are about equal.")
    return "A tie: the differences are too small to matter. Either setup is fine."
