"""play: marks, minutes, and conclusions that don't blame good hardware."""

import threading

from pollbench import play
from pollbench.play import (
    BUCKET_S,
    Bucket,
    PlayResult,
    bucket_for_mark,
    correlate_marks,
    dominant_app,
    fmt_minutes,
    marks_note,
    play_verdict,
)
from pollbench.reader import PRIORITY_PROFILES

MINUTE = int(BUCKET_S * 1e9)


def verdict(**kw):
    return play_verdict(PlayResult(**{
        "device": "Pad", "minutes": 60.0, "total_reports": 1_000_000,
        "dev_state": "active", "dev_checked": 999_000, **kw}))


def test_a_mark_is_matched_to_what_was_measured_around_it():
    mark = 5 * MINUTE
    near_gap, far_gap = (mark, mark + 4_000_000), (9 * MINUTE, 9 * MINUTE + 4_000_000)
    assert correlate_marks([mark], [near_gap], [mark + 500_000]) == (1, 0, 0)
    assert correlate_marks([mark], [near_gap], []) == (0, 1, 0)
    assert correlate_marks([mark], [far_gap], [9 * MINUTE]) == (0, 0, 1)


def test_marks_outside_the_session_are_dropped():
    start = 1_000_000_000
    assert bucket_for_mark(start + MINUTE // 2, start, 10) == 0
    assert bucket_for_mark(start + MINUTE * 3 // 2, start, 10) == 1
    assert bucket_for_mark(start - 1, start, 10) is None
    assert bucket_for_mark(start + 20 * MINUTE, start, 10) is None


def test_nothing_lost():
    style, text = verdict(marks=3, marks_clean=3)
    assert style == "green"
    assert "999,000 checked" in text
    assert "3 moments you marked, reports arrived normally" in text


def test_losses_while_pollbench_kept_up():
    style, text = verdict(total_dev_missed=600, host_stall_pct=0.05)
    assert style == "red"
    assert "600 of" in text and "another cable" in text


def test_dropouts_too_long_to_count_are_losses():
    assert verdict(dev_jumps=1)[0] == "red"


def test_losses_pollbench_may_have_caused_blame_nobody():
    for cause in ({"yielded_priority": True}, {"host_stall_pct": 4.2}):
        style, text = verdict(total_dev_missed=600, **cause)
        assert style == "yellow"
        assert "may not be your hardware" in text and "another cable" not in text


def test_without_a_counter_it_says_what_it_cannot_know():
    style, text = verdict(dev_state="off", dev_checked=0, total_gaps=40, worst_gap_ms=9.5)
    assert style == "yellow"
    assert "can't tell lost reports from late ones" in text
    assert "yield" not in text


def test_hardly_any_reports():
    assert "NOT ENOUGH DATA" in verdict(total_reports=10)[1]


def test_marks_note_lists_every_cause():
    assert marks_note(PlayResult()) == ""
    note = marks_note(PlayResult(marks=3, marks_with_device_loss=1,
                                 marks_with_host_gap=1, marks_clean=1))
    assert "1 near lost reports, 1 near a long gap, 1 with nothing unusual" in note


def test_durations_are_not_rounded_away():
    assert [fmt_minutes(m) for m in (0.3, 7.5, 63.4)] == ["18 s", "7.5 min", "63 min"]


def test_program_in_front_during_losses():
    buckets = [
        Bucket(reports=100, apps={"game.exe": 30, "chat.exe": 2}),
        Bucket(reports=100, dev_missed=5, apps={"explorer.exe": 9}),
    ]
    assert buckets[0].top_app() == "game.exe"
    assert dominant_app(buckets) == "game.exe"
    assert dominant_app(buckets, only_with_loss=True) == "explorer.exe"
    assert dominant_app([]) == Bucket().top_app() == ""


def test_stop_without_a_play_session_cleans_up():
    assert play.request_stop(wait_s=0.2) is False
    assert not play.STOP_FILE.exists()


def test_stop_is_answered_by_a_play_session():
    def session():
        while not play.STOP_FILE.exists():
            pass
        play.clear_stop_request()
    threading.Thread(target=session, daemon=True).start()
    assert play.request_stop(wait_s=5) is True


def test_stop_request_is_removed_even_if_the_file_is_still_open():
    play.STOP_FILE.parent.mkdir(parents=True, exist_ok=True)
    file = play.STOP_FILE.open("w")  # Windows does not remove an open file
    threading.Timer(0.1, file.close).start()
    play.clear_stop_request()
    assert not play.STOP_FILE.exists()


def test_yielding_is_lower_than_the_default():
    for a, b in zip(PRIORITY_PROFILES["yield"], PRIORITY_PROFILES["measure"]):
        assert a < b
