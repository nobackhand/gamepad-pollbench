import pytest


@pytest.fixture(autouse=True)
def private_home(tmp_path, monkeypatch):
    """No test may touch the sessions of whoever runs it."""
    from pollbench import play, sessions
    monkeypatch.setattr(sessions, "SESSIONS_DIR", tmp_path / "home" / "sessions")
    monkeypatch.setattr(play, "STOP_FILE", tmp_path / "home" / "stop-play")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
