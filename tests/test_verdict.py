"""Verdicts: the right conclusion, and no blame without evidence."""

import re

import pytest

from pollbench.headless import EXIT_CODES
from pollbench.stats import Engine, verdict_full

from streams import continue_with, engine_with


def judge(eng, expect=None, kind="controller", **changes):
    s = eng.snapshot()
    for k, v in changes.items():
        setattr(s, k, v)
    style, text, code = verdict_full(s, expect, kind)
    assert code in EXIT_CODES
    return style, text, code


def test_exit_codes_are_distinct_and_two_means_error():
    assert EXIT_CODES["holding"] == 0
    assert len(set(EXIT_CODES.values())) == len(EXIT_CODES)
    assert 2 not in EXIT_CODES.values()


@pytest.mark.parametrize("rate", [125, 250, 500, 1000, 8000])
def test_a_steady_controller_is_good_at_every_rate(rate):
    interval = 10**9 // rate
    eng = engine_with(interval, 3000, jitter_ns=interval // 20)
    for expect, words in ((None, "STEADY AT"), (rate, "HOLDING")):
        style, text, code = judge(eng, expect)
        assert (style, code) == ("green", "holding")
        assert text.startswith(f"{words} {rate:,} Hz")


def test_slower_than_expected():
    style, text, code = judge(engine_with(1_000_000, 3000), 8000)
    assert (style, code) == ("red", "not_holding")
    assert "NOT HOLDING 8,000 Hz" in text and "about 1,000 Hz" in text


def test_nothing_measured_and_too_fast_to_measure():
    assert judge(Engine())[2] == "insufficient"
    _, text, code = judge(engine_with(20_000, 60_000), 8000)
    assert code == "insufficient" and "TOO FAST" in text


def test_gaps_on_a_quiet_pc_point_to_port_and_cable():
    eng = engine_with(125_000, 5000, gap_every=300, gap_ns=4_000_000)
    style, text, code = judge(eng, 8000)
    assert (style, code) == ("yellow", "unstable")
    assert "cable" in text and "stick" in text


def test_gaps_on_a_busy_pc_blame_nobody():
    eng = engine_with(125_000, 5000, gap_every=300, gap_ns=4_000_000)
    n = eng.snapshot().big_gaps
    for sign in ({"host_overlap": n}, {"gaps_buffered": n}, {"host_stall_pct": 5.0}):
        style, text, code = judge(eng, 8000, **sign)
        assert (style, code) == ("yellow", "contaminated")
        assert "says nothing about" in text and "another cable" not in text


def test_unusual_rate_suggests_moving_a_stick():
    _, text, code = judge(engine_with(1_600_000, 1000))
    assert code == "unstable" and "stick" in text


def test_advice_fits_the_device():
    eng = engine_with(125_000, 5000, gap_every=300, gap_ns=4_000_000)
    assert "mouse moving" in judge(eng, kind="mouse")[1]
    assert "stick" not in judge(eng, kind="mouse")[1]
    assert "Bluetooth" in judge(eng, kind="bluetooth")[1]


def test_counter_shows_nothing_missing_despite_gaps():
    eng = engine_with(125_000, 9000, gap_every=3000, gap_ns=4_000_000, counter=True)
    style, text, code = judge(eng, 8000)
    assert eng.snapshot().big_gaps
    assert (style, code) == ("green", "holding")
    # Only what the counter really checked is claimed.
    checked = int(re.search(r"none of ([\d,]+)", text)[1].replace(",", ""))
    assert checked == eng.dev.checked < eng._raw_count


def test_lost_reports_count_even_without_long_gaps():
    eng = engine_with(125_000, 5000, counter=True)
    style, text, code = judge(eng, 8000, dev_missed=3)
    assert (style, code) == ("red", "not_holding")
    assert "3 of" in text


def test_dropouts_too_long_to_count_are_not_nothing():
    _, text, code = judge(engine_with(125_000, 5000, counter=True), 8000, dev_jumps=2)
    assert code == "not_holding" and "2 dropouts too long to count" in text


def test_lost_reports_on_a_busy_pc_blame_nobody():
    eng = engine_with(125_000, 5000, counter=True)
    _, text, code = judge(eng, 8000, dev_missed=3, host_stall_pct=4.0)
    assert code == "contaminated" and "another cable" not in text


def test_right_median_but_far_too_few_reports_is_not_holding_up():
    eng = engine_with(125_000, 5000, counter=True)
    code = judge(eng, 8000, mean_hz=3000.0, p999_us=9000.0, big_gaps=50)[2]
    assert code == "unstable"


def test_silence_is_mentioned():
    eng = engine_with(1_000_000, 1000)
    continue_with(eng, [5_000_000_000] + [1_000_000] * 10)
    assert "Reports stopped 1 time for 1.5 s" in judge(eng)[1]


def test_selftest_talks_about_the_pc():
    good = judge(engine_with(125_000, 5000), 8000, kind="selftest")
    assert good[2] == "holding" and good[1].startswith("PASSED:")
    slow = judge(engine_with(250_000, 5000), 8000, kind="selftest")
    assert slow[2] == "not_holding" and "cable" not in slow[1]
