"""Saving, loading, exporting."""

from array import array

import pytest

from pollbench import sessions
from pollbench.system import PollBenchError, tidy_path

from streams import engine_with


def save(name, eng=None, **kw):
    eng = eng or engine_with(1_000_000, 1000)
    return sessions.save_session(name, eng.snapshot(), eng.all_intervals, "Pad", 1000, **kw)


def test_save_load_export(tmp_path):
    save("front port")
    s = sessions.load_session("front port")
    assert s["name"] == "front_port"
    assert s["summary"]["median_hz"] == 1000
    assert s["verdict_code"] == "holding"
    out = sessions.export_csv("front port", tmp_path / "out.csv")
    lines = out.read_text().splitlines()
    assert lines[0] == "interval_ns" and set(lines[1:]) == {"1000000"}


def test_an_existing_session_is_never_overwritten():
    assert save("test").stem == "test"
    assert save("test").stem == "test-2"
    assert save("test").stem == "test-3"
    assert save("test-2", replace=True).stem == "test-2"
    assert len(sessions.list_sessions()) == 3


def test_export_does_not_overwrite(tmp_path):
    save("test")
    target = tmp_path / "mine.csv"
    target.write_text("important")
    with pytest.raises(PollBenchError, match="already exists"):
        sessions.export_csv("test", target)
    assert target.read_text() == "important"


def test_export_without_intervals_explains():
    save("evening", engine_with(1_000_000, 1000, retain_intervals=False))
    with pytest.raises(PollBenchError, match="Play sessions"):
        sessions.export_csv("evening", None)


@pytest.mark.parametrize("name, file_name", [
    ("../../evil", "_.._evil"), ("a/b\\c:d", "a_b_c_d"), ("CON", "_CON"), ("nul.txt", "_nul.txt"),
])
def test_names_are_safe_as_file_names(name, file_name):
    assert sessions.safe_name(name) == file_name


@pytest.mark.parametrize("name", ["", "..", "."])
def test_unusable_names_are_refused(name):
    with pytest.raises(PollBenchError):
        sessions.safe_name(name)


def test_missing_and_damaged_files():
    with pytest.raises(PollBenchError, match="Nothing is saved yet"):
        sessions.load_session("nothing")
    save("good")
    (sessions.SESSIONS_DIR / "bad.json").write_text("{")
    (sessions.SESSIONS_DIR / "odd.json").write_text("[1]")
    assert [s["name"] for s in sessions.list_sessions()] == ["good"]
    with pytest.raises(PollBenchError, match="damaged"):
        sessions.load_session("bad")
    with pytest.raises(PollBenchError, match="Saved: good"):
        sessions.load_session("nothing")


def test_nothing_measured_can_be_saved_and_read():
    from pollbench.stats import Snapshot
    sessions.save_session("empty", Snapshot(), array("q"), "Pad", None)
    assert sessions.load_session("empty")["verdict_code"] == "insufficient"


def test_paths_on_screen_do_not_show_the_user_name(monkeypatch):
    from pathlib import Path
    assert tidy_path(Path.home() / "x" / "y").startswith("~")
    assert str(Path.home()) not in tidy_path(Path.home() / "x")
