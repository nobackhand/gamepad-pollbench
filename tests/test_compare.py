"""Comparing two sessions."""

from pollbench.compare import compare_sessions, snapshot_to_session

from streams import engine_with


def make(name, *, p5=120, p95=140, p999=200, jitter=10, gaps=0, dur=60, stall=0.0,
         buffered=0, expect=8000, hz=8000, state="off", missed=0, n=10000):
    return {
        "name": name, "expect_hz": expect, "duration_s": dur, "device": "Pad",
        "summary": {
            "median_hz": hz, "mean_hz": hz, "p5_us": p5, "p95_us": p95, "p999_us": p999,
            "jitter_us": jitter, "max_gap_ms": 1.0, "big_gaps": gaps,
            "gaps_buffered": buffered, "host_overlap": 0, "host_stall_pct": stall,
            "nominal_hz": hz, "n_intervals": n, "dev_state": state, "dev_missed": missed,
        },
    }


def row(rows, start):
    return next(r for r in rows if r.label.startswith(start))


def test_waiting_reports_are_not_fast_reports():
    rows, _ = compare_sessions(make("a", p5=9), make("b", p5=118))
    assert row(rows, "5 %").winner == "b"


def test_the_rate_never_decides():
    rows, _ = compare_sessions(make("a", hz=7990), make("b", hz=8005))
    assert row(rows, "Typical rate").scored is False


def test_gaps_count_per_minute():
    rows, text = compare_sessions(make("short", gaps=10, dur=60),
                                  make("long", gaps=12, dur=600))
    assert row(rows, "Long gaps").winner == "b"
    assert "'long' is better" in text


def test_small_differences_are_a_tie():
    rows, text = compare_sessions(make("a", p999=200), make("b", p999=205))
    assert row(rows, "99.9 %").winner is None
    assert text.startswith("A tie")


def test_slow_end_decides_when_gaps_are_equal():
    _, text = compare_sessions(make("a", p999=1000), make("b", p999=400))
    assert "'b' is slightly better" in text


def test_a_busy_pc_means_no_winner():
    _, text = compare_sessions(make("loaded", gaps=20, buffered=15), make("clean"))
    assert text.startswith("No winner") and "'loaded'" in text


def test_a_busy_pc_means_no_winner_even_with_losses():
    _, text = compare_sessions(make("a", stall=5.0, state="active", missed=9),
                               make("b", state="active"))
    assert text.startswith("No winner")
    assert "no reports went missing" not in text


def test_busy_but_nothing_lost_is_mentioned():
    _, text = compare_sessions(make("a", stall=5.0, state="active"),
                               make("b", state="active"))
    assert "no reports went missing" in text


def test_lost_reports_count_more_than_gaps():
    rows, text = compare_sessions(make("a", gaps=3, state="active"),
                                  make("b", state="active", missed=40))
    assert row(rows, "Lost").winner == "a"
    assert "'a' is better: 0.0 against 40.0 lost reports per minute" in text


def test_lost_reports_count_per_minute():
    _, text = compare_sessions(make("a", dur=60, state="active", missed=10),
                               make("b", dur=600, state="active", missed=20))
    assert "'b' is better" in text and "repeat them" in text


def test_lost_reports_need_a_counter_on_both_sides():
    rows, _ = compare_sessions(make("a", state="active", missed=5), make("b"))
    assert row(rows, "Lost").scored is False


def test_different_rates_have_no_smoother_one():
    _, text = compare_sessions(make("a", hz=1000, expect=None), make("b", expect=None))
    assert "different rates" in text and "'b' is the faster one" in text


def test_too_little_data():
    _, text = compare_sessions(make("a", n=20), make("b"))
    assert "too few reports in 'a'" in text


def test_live_comparison_scores_only_gaps():
    rows, text = compare_sessions(make("live", p999=400), make("b", p999=1000), live=True)
    assert not any(row(rows, k).scored for k in ("99.9 %", "Jitter", "5 %", "95 %"))
    assert "pollbench diff" in text
    _, text = compare_sessions(make("live"), make("b", gaps=30), live=True)
    assert "'live' is better" in text


def test_a_running_measurement_can_be_compared():
    eng = engine_with(125_000, 8000)
    live = snapshot_to_session("live", eng.snapshot(), "Pad", 8000)
    rows, text = compare_sessions(live, make("b"), live=True)
    assert rows and text
