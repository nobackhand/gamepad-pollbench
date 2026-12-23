"""The controller's own report counter."""

from pollbench.acquisition import probe_counter_offset
from pollbench.devtrack import U32, VALIDATE_N, DeviceTrack

from streams import engine_with

TICK = 1000


def active_track():
    """A track in use, and the last counter value it saw."""
    dt = DeviceTrack()
    for i in range(VALIDATE_N + 1):
        dt.add(i & 0xFF, i * TICK)
    assert dt.state == "active"
    return dt, VALIDATE_N & 0xFF


def test_random_values_are_not_trusted():
    dt = DeviceTrack()
    for i in range(VALIDATE_N + 1):
        dt.add((i * 37) & 0xFF, i * TICK)
    assert dt.state == "disabled"
    assert dt.missed == 0


def test_skipped_numbers_are_missing_reports():
    dt, last = active_track()
    dt.add((last + 4) & 0xFF, 0)
    assert (dt.missed, dt.checked) == (3, 1)


def test_repeats_and_jumps_are_not_counted_as_missing():
    dt, last = active_track()
    dt.add(last, 0)
    assert dt.duplicates == 1
    dt.add((last + 200) & 0xFF, 0)
    assert (dt.jumps, dt.missed) == (1, 0)
    dt.add((last + 201) & 0xFF, 0)
    assert (dt.jumps, dt.missed) == (1, 0)
    assert dt.summary_line().endswith("1 jump")


def test_wraparound_is_normal():
    dt = DeviceTrack()
    start = U32 - TICK * (VALIDATE_N // 2)
    for i in range(VALIDATE_N + 300):
        dt.add(i & 0xFF, (start + i * TICK) % U32)
    assert dt.state == "active"
    assert (dt.missed, dt.jumps, dt.device_irregular) == (0, 0, 0)


def test_a_clock_slower_than_the_reports_does_not_matter():
    dt = DeviceTrack()
    for i in range(VALIDATE_N + 100):
        dt.add(i & 0xFF, (i // 8) * TICK)
    assert dt.state == "active"
    assert (dt.missed, dt.device_irregular) == (0, 0)


def test_after_a_reconnect_it_is_checked_again_but_results_stay():
    dt, last = active_track()
    dt.add((last + 3) & 0xFF, 0)
    dt.reset_continuity()
    assert dt.state == "validating"
    assert dt.reported_state == "active"
    assert dt.missed == 2


def test_reports_skipped_during_a_pause_are_not_lost():
    eng = engine_with(125_000, 5000, counter=True)
    ts, n = eng._prev, eng._raw_count
    eng.break_continuity()
    eng.feed([(ts + 10**9 + i * 125_000, (n + 40 + i) & 0xFF, 0) for i in range(500)])
    s = eng.snapshot()
    assert s.dev_state == "active"
    assert s.dev_clean


def report(position, value, first=0):
    r = [first] + [0] * 63
    r[position] = value & 0xFF
    return r


def test_counter_is_found_with_and_without_report_id():
    assert probe_counter_offset([report(7, i, 1) for i in range(64)]) == 7
    assert probe_counter_offset([report(6, i) for i in range(64)]) == 6


def test_no_counter_is_found_where_there_is_none():
    assert probe_counter_offset([[1] + [7] * 63 for _ in range(64)]) is None
    assert probe_counter_offset([[1] * 10 for _ in range(64)]) is None
