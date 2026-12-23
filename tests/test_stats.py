"""Statistics: rate, percentiles, gaps, breaks."""

from pollbench.stats import Engine, nearest_standard_rate, percentile

from streams import continue_with, engine_with


def test_percentile():
    vals = list(range(1, 101))
    assert percentile(vals, 50) == 50.5
    assert percentile(vals, 5) == 5.95
    assert percentile([], 50) == 0.0
    assert percentile([7], 99) == 7.0


def test_nearest_standard_rate():
    assert nearest_standard_rate(7950) == 8000
    assert nearest_standard_rate(1010) == 1000
    assert nearest_standard_rate(560) == 500
    assert nearest_standard_rate(600) is None
    assert nearest_standard_rate(3000) is None
    assert nearest_standard_rate(0) is None


def test_rate_is_measured_and_warmup_skipped():
    s = engine_with(125_000, 5000, jitter_ns=3_000).snapshot()
    assert abs(s.median_hz - 8000) < 200
    assert s.nominal == 8000
    assert s.n_warmup_discarded > 0
    assert abs(s.measured_s - s.n_total * 125e-6) < 0.01


def test_gap_followed_by_waiting_reports_counts_as_buffered():
    eng = engine_with(125_000, 100)
    gaps = continue_with(eng, [4_000_000] + [10_000] * 6 + [125_000] * 50)
    s = eng.snapshot()
    assert len(gaps) == s.big_gaps == s.gaps_buffered == 1
    start, end = s.gap_windows[0]
    assert end - start == 4_000_000


def test_gap_with_normal_reports_after_it_is_not_buffered():
    eng = engine_with(125_000, 100)
    continue_with(eng, [4_000_000] + [125_000] * 50)
    s = eng.snapshot()
    assert (s.big_gaps, s.gaps_buffered) == (1, 0)


def test_normal_intervals_of_a_slow_controller_are_no_gaps():
    # At 250 Hz every interval is longer than 2 ms.
    s = engine_with(4_000_000, 1000, jitter_ns=100_000).snapshot()
    assert s.big_gaps == 0
    assert s.gap_threshold_ms > 7


def test_one_missing_report_of_a_slow_controller_is_a_gap():
    eng = engine_with(4_000_000, 1000)
    continue_with(eng, [8_000_000, 4_000_000])
    assert eng.snapshot().big_gaps == 1


def test_a_long_silence_is_a_pause_and_not_a_gap():
    eng = engine_with(1_000_000, 1000)
    before = eng.snapshot()
    continue_with(eng, [30_000_000_000] + [1_000_000] * 100)
    s = eng.snapshot()
    assert s.quiet_periods == 1
    assert s.big_gaps == 0
    assert s.max_gap_ms < 2
    assert s.measured_s - before.measured_s < 0.2


def test_pause_and_reconnect_create_no_interval():
    for pause in (Engine.break_continuity, lambda e: e.feed([None])):
        eng = engine_with(125_000, 2000)
        pause(eng)
        eng.feed([60_000_000_000 + i * 125_000 for i in range(500)])
        assert eng.snapshot().max_gap_ms < 1


def test_without_keeping_intervals_the_numbers_are_the_same():
    a = engine_with(125_000, 20000, window=4096)
    b = engine_with(125_000, 20000, window=4096, retain_intervals=False)
    assert len(a.all_intervals) == a.n_total
    assert len(b.all_intervals) == 0
    assert a.snapshot() == b.snapshot()
    b.reset()
    assert b.retain_intervals is False


def test_final_numbers_cover_the_whole_run():
    eng = engine_with(1_000_000, 5000, window=1000)
    continue_with(eng, [125_000] * 1000)
    assert abs(eng.snapshot().median_hz - 8000) < 1
    whole = eng.snapshot(whole_run=True)
    assert abs(whole.median_hz - 1000) < 1
    assert whole.n_window == whole.n_total
