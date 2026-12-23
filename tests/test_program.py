"""The program as a user starts it, with stand-in controllers (tests/standin).

These check what is said and that everything ends properly. They don't check
exact timing, because the computer running the tests may be busy.
"""

import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
WINDOWS = sys.platform == "win32"


def environment(standin, **extra):
    env = {**os.environ, "COLUMNS": "100", **extra}
    env.pop("PYTHONPATH", None)
    if standin is not None:
        env["PYTHONPATH"] = str(ROOT / "tests" / "standin")
        env["POLLBENCH_STANDIN"] = standin
    return env


def start(*args, standin="dualsense@500", **extra):
    return subprocess.Popen(
        [sys.executable, "-m", "pollbench", *args], cwd=ROOT, text=True,
        encoding="utf-8", stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        stdin=subprocess.DEVNULL, env=environment(standin, PYTHONIOENCODING="utf-8", **extra))


def finish(proc, timeout=40):
    """(exit code, output with single spaces). Fails on any traceback."""
    out, err = proc.communicate(timeout=timeout)
    assert "Traceback" not in out + err, out + err
    return proc.returncode, re.sub(r"\s+", " ", out), err


def run(*args, **kw):
    return finish(start(*args, **kw))


def test_overview_version_and_typing_mistakes():
    assert "pollbench record NAME" in run("--help")[1]
    assert run("--version")[1].startswith("PollBench ")
    code, _, err = run("recrod", "x")
    assert code == 2 and "no command 'recrod'" in err
    for bad in (["--duration", "-1"], ["--expect", "fast"], ["--window", "0"],
                ["selftest", "--rate", "0"], ["play", "--minutes", "0"]):
        code, _, err = run(*bad)
        assert code == 2 and "is not" in err


@pytest.mark.skipif(WINDOWS, reason="about other systems")
def test_other_systems_are_told_plainly():
    for args in ([], ["list"], ["play"], ["mouse"], ["loadtest"], ["stop"]):
        code, out, _ = run(*args, standin=None)
        assert code == 2 and "can only measure on Windows" in out
    code, out, _ = run("--json", "--duration", "1", standin=None)
    assert code == 2 and "Windows" in json.loads(out)["error"]
    assert run("sessions", standin=None)[0] == 0


def test_selftest_needs_no_controller():
    code, out, _ = run("selftest", "--rate", "500", "--duration", "2", standin=None)
    assert code == 0
    assert "Selftest at 500 Hz" in out


def test_no_controller():
    code, out, _ = run(standin="")
    assert code == 2 and "No controller found" in out
    code, out, _ = run("list", standin="")
    assert code == 1 and "No controller found" in out


def test_controller_held_by_another_program():
    code, out, _ = run("--duration", "2", standin="dualsense:busy")
    assert code == 2 and "Could not open Sony DualSense" in out


def test_two_controllers():
    two = "generic@250+dualsense@500"
    code, out, _ = run("list", standin=two)
    assert code == 0 and "Gamepad [test]" in out
    _, out, _ = run("--duration", "1", standin=two)
    assert "2 controllers found, measuring number 0" in out and "DualSense" in out
    _, out, _ = run("--duration", "1", "--device", "1", standin=two)
    assert "Gamepad [test]" in out and "found" not in out
    _, out, _ = run("--duration", "1", "--device", "1234:5678", standin=two)
    assert "Gamepad [test]" in out
    for bad in ("7", "one", "zz:1"):
        assert run("--duration", "1", "--device", bad, standin=two)[0] == 2


def test_unplugged_during_a_run():
    code, out, _ = run("--duration", "7", "--json", standin="dualsense@500:unplug=2-3")
    d = json.loads(out)
    assert d["device_status"] == "running"  # it came back
    assert d["summary"]["n_total"] > 1000
    assert d["summary"]["max_gap_ms"] < 900  # the outage is no gap
    assert d["duration_s"] < 6.5


def test_falling_asleep_and_waking_up():
    _, out, _ = run("--duration", "6", "--json", standin="generic@250:sleep=1.5-4")
    d = json.loads(out)
    assert d["device_status"] == "running"
    assert d["summary"]["quiet_periods"] == 1
    assert d["summary"]["max_gap_ms"] < 1000


def test_a_controller_that_sends_nothing():
    code, out, _ = run("record", "quiet", "--duration", "2.5", standin="generic:still")
    assert code == 0
    assert "NOT ENOUGH DATA" in out and "keep a stick moving" in out
    assert "Nothing to save" in out


def test_a_very_short_run():
    code, out, _ = run("--duration", "0.2")
    assert code == 0
    assert "NOT ENOUGH DATA" in out and "at least 5 seconds" in out


def test_record_compare_export(tmp_path):
    for name in ("front", "back"):
        code, out, _ = run("record", name, "--duration", "3", "--expect", "500")
        assert code == 0 and f"Saved as '{name}'" in out
        assert str(tmp_path) not in out
    code, out, _ = run("sessions")
    assert "front" in out and "back" in out and str(tmp_path) not in out
    code, out, _ = run("diff", "front", "back")
    assert code == 0 and "Long gaps per minute" in out
    code, out, _ = run("export", "front", "-o", str(tmp_path / "f.csv"))
    assert code == 0 and (tmp_path / "f.csv").stat().st_size > 1000
    code, out, _ = run("--duration", "2", "--baseline", "front")
    assert code == 0 and "Compared with 'front'" in out
    for missing in (["diff", "front", "x"], ["export", "x"], ["--baseline", "x"]):
        code, out, _ = run(*missing)
        assert code == 2 and "There is no session 'x'" in out


def test_json_is_one_object_even_for_errors():
    code, out, _ = run("record", "j", "--json", "--duration", "2", "--expect", "500")
    d = json.loads(out)
    assert d["schema"] == 1 and d["session_saved"].endswith("j.json")
    assert d["session_saved"].startswith("~")  # no user name in what people post
    assert code in (0, 3, 4, 5)
    for args in (["--json"], ["--json", "--duration", "1", "--device", "9"],
                 ["--json", "--duration", "1", "--baseline", "x"]):
        code, out, _ = run(*args)
        assert code == 2 and json.loads(out)["error"]


def test_loadtest():
    code, out, _ = run("loadtest", "--phase-duration", "2")
    assert code in (0, 3, 6) and "PC busy" in out
    code, out, _ = run("loadtest", "--phase-duration", "2", "--json", "--inproc")
    assert set(json.loads(out)["phases"]) == {"idle", "load"}


def test_play_is_ended_by_stop():
    proc = start("play", "evening", standin="dualsense@500:unplug=2-3")
    time.sleep(6)
    code, out, _ = run("stop")
    assert code == 0 and "is finishing" in out
    code, out, _ = finish(proc)
    assert code in (0, 3)
    assert "The controller was gone 1 time" in out and "Saved as 'evening'" in out
    code, out, _ = run("stop")
    assert code == 1 and "No play session" in out


def test_play_without_access_to_the_controller():
    code, out, _ = run("play", "--minutes", "0.1", standin="dualsense:busy")
    assert code == 2 and "Could not open" in out


@pytest.mark.skipif(WINDOWS, reason="Ctrl+C can't be sent to another process here")
@pytest.mark.parametrize("args", [[], ["play"], ["loadtest"], ["--inproc"],
                                  ["--json", "--duration", "60"]])
def test_ctrl_c(args):
    env = environment("dualsense@500", PYTHONIOENCODING="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-m", "pollbench", *args], cwd=ROOT, text=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, start_new_session=True)
    time.sleep(4)
    os.killpg(proc.pid, signal.SIGINT)  # like a terminal: to all its processes
    asked = time.monotonic()
    code, out, err = finish(proc, timeout=15)
    assert time.monotonic() - asked < 6
    assert code == (130 if args in (["loadtest"], ["--json", "--duration", "60"]) else 0)
    assert out


def test_output_to_a_file_that_is_not_utf8():
    env = environment("dualsense@500", PYTHONIOENCODING="cp1252")
    for args in (["--duration", "2"], ["list"], ["loadtest", "--phase-duration", "1"]):
        r = subprocess.run([sys.executable, "-m", "pollbench", *args], cwd=ROOT,
                           capture_output=True, env=env, timeout=40)
        assert b"Traceback" not in r.stderr
        r.stdout.decode("ascii")


@pytest.mark.skipif(WINDOWS, reason="needs a Unix pseudo-terminal")
@pytest.mark.parametrize("columns, rows, no_color", [
    (120, 30, False), (80, 24, True), (40, 15, False), (24, 8, False)])
def test_live_screen_fits_the_terminal(columns, rows, no_color):
    import fcntl
    import pty
    import struct
    import termios
    env = environment("dualsense@500", TERM="xterm-256color")
    del env["COLUMNS"]
    if no_color:
        env["NO_COLOR"] = "1"
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", rows, columns, 0, 0))
    proc = subprocess.Popen([sys.executable, "-m", "pollbench"], cwd=ROOT, env=env,
                            stdin=slave, stdout=slave, stderr=slave)
    os.close(slave)
    os.set_blocking(master, False)
    out, sent, began = b"", 0, time.monotonic()
    while proc.poll() is None and time.monotonic() - began < 25:
        try:
            out += os.read(master, 65536)
        except (BlockingIOError, OSError):
            pass
        if sent < 6 and time.monotonic() - began > 2.5 + sent * 0.4:
            os.write(master, b"  rs q"[sent:sent + 1])
            sent += 1
        time.sleep(0.01)
    try:
        out += os.read(master, 65536)
    except (BlockingIOError, OSError):
        pass
    os.close(master)
    assert proc.returncode == 0
    text = out.decode("utf-8", "ignore")
    assert "Traceback" not in text
    assert "PAUSED" in text and "quit" in text
    if no_color:
        assert not re.search(r"\x1b\[[\d;]*3[0-7]m", text)


@pytest.mark.skipif(not WINDOWS, reason="Raw Input is part of Windows")
def test_mouse_listener_starts_and_stops():
    from pollbench.mouse import MouseReader
    reader = MouseReader()
    reader.start()
    for _ in range(50):
        if reader.status != "starting":
            break
        time.sleep(0.1)
    status, detail = reader.status, reader.status_detail
    reader.stop()
    reader.join(timeout=5)
    assert status in ("running", "silent"), detail
    assert not reader.is_alive()


@pytest.mark.skipif(not WINDOWS, reason="needs the real Windows")
def test_the_real_library_on_windows():
    code, out, _ = run("list", standin=None)
    assert code in (0, 1)
    code, _, _ = run("list", "--all", standin=None)
    assert code in (0, 1)


def test_no_module_uses_the_network():
    for file in (ROOT / "pollbench").glob("*.py"):
        used = set(re.findall(r"^\s*(?:import|from) (\w+)", file.read_text("utf-8"), re.M))
        assert not used & {"socket", "ssl", "http", "urllib", "ftplib", "smtplib",
                           "asyncio", "requests", "httpx"}, file.name
