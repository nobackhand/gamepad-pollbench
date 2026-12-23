"""play: measure during a real game, then report.

Start it, play, press Ctrl+C when done (or run `pollbench stop`).

- A timeline per minute, so that a stutter you felt can be matched to a time.
- A hotkey that works inside the game marks "I felt lag just now". Every mark
  is compared with what was measured in the seconds around it.
- Nothing touches the game itself. PollBench asks Windows which program is in
  front, to tell losses during the game from losses on the desktop. That name
  is only shown in the report; it is not saved.
"""

from __future__ import annotations

import ctypes
import math
import sys
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .stats import MIN_INTERVALS, loss_text, plural
from .system import PollBenchError, tidy_path

BUCKET_S = 60.0
MARK_WINDOW_NS = 3_000_000_000  # 3 s before and after a mark
MAX_ROWS = 60

# `pollbench stop` creates this file; a running play session sees it, removes
# it and finishes. For sessions in another window or in the background.
STOP_FILE = Path.home() / ".pollbench" / "stop-play"

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_NOREPEAT = 0x4000
WM_QUIT = 0x0012
WM_HOTKEY = 0x0312

# Tried in this order, because games and overlays often use some of them.
HOTKEY_CANDIDATES = [
    (MOD_CONTROL | MOD_ALT, 0x4D, "Ctrl+Alt+M"),
    (MOD_CONTROL | MOD_ALT, 0x4C, "Ctrl+Alt+L"),
    (MOD_CONTROL | MOD_SHIFT, 0x7B, "Ctrl+Shift+F12"),
    (MOD_CONTROL | MOD_ALT, 0x91, "Ctrl+Alt+ScrollLock"),
    (0, 0x91, "ScrollLock"),
    (0, 0x13, "Pause"),
]


def foreground_app() -> str:
    """Program name of the window in front, such as 'game.exe', or ''."""
    try:
        user32 = ctypes.windll.user32
        k32 = ctypes.windll.kernel32
        # Without these types ctypes cuts 64-bit handles to 32 bits, which
        # fails only now and then.
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.GetWindowThreadProcessId.argtypes = [
            wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD)]

        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return ""
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return ""
        # PROCESS_QUERY_LIMITED_INFORMATION: the name only, no admin rights needed
        h = k32.OpenProcess(0x1000, False, pid.value)
        if not h:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(512)
            size = wintypes.DWORD(512)
            if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                return buf.value.rsplit("\\", 1)[-1].lower()
        finally:
            k32.CloseHandle(h)
    except (AttributeError, OSError):
        pass
    return ""


def clear_stop_request() -> None:
    # Windows refuses to remove a file while `pollbench stop` is still writing
    # it or a virus scanner looks at it. That takes a moment, so try again.
    for _ in range(50):
        try:
            STOP_FILE.unlink(missing_ok=True)
            return
        except OSError:
            time.sleep(0.01)


def request_stop(wait_s: float = 4.0) -> bool:
    """Ask a running play session to finish. False if none answered."""
    STOP_FILE.parent.mkdir(parents=True, exist_ok=True)
    STOP_FILE.write_text("stop")
    deadline = time.perf_counter() + wait_s
    while time.perf_counter() < deadline:
        if not STOP_FILE.exists():
            return True
        time.sleep(0.1)
    clear_stop_request()
    return False


class LagMarker(threading.Thread):
    """The hotkey. It works while the game is in front."""

    def __init__(self) -> None:
        super().__init__(daemon=True, name="pollbench-marker")
        self.marks: list[int] = []
        self.hotkey = ""  # empty: none could be registered
        self.ready = threading.Event()
        self._tid = 0

    def stop(self) -> None:
        if self._tid:
            ctypes.windll.user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)

    def run(self) -> None:
        try:
            user32 = ctypes.windll.user32
            tid = ctypes.windll.kernel32.GetCurrentThreadId()
        except AttributeError:  # not Windows
            self.ready.set()
            return
        for mods, vk, label in HOTKEY_CANDIDATES:
            if user32.RegisterHotKey(None, 1, mods | MOD_NOREPEAT, vk):
                self.hotkey = label
                self._tid = tid
                break
        self.ready.set()
        if not self.hotkey:
            return
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == WM_HOTKEY:
                self.marks.append(time.perf_counter_ns())
        user32.UnregisterHotKey(None, 1)


@dataclass
class Bucket:
    """One minute."""
    index: int = 0
    reports: int = 0
    gaps: int = 0
    max_gap_ns: int = 0
    dev_missed: int = 0
    marks: int = 0
    clock: str = ""                           # when it began, e.g. "20:15"
    apps: dict = field(default_factory=dict)  # program in front -> samples

    def top_app(self) -> str:
        return max(self.apps, key=self.apps.get) if self.apps else ""


def dominant_app(buckets: list[Bucket], only_with_loss: bool = False) -> str:
    tally: dict[str, int] = {}
    for b in buckets:
        if only_with_loss and not b.dev_missed:
            continue
        for app, n in b.apps.items():
            tally[app] = tally.get(app, 0) + n
    return max(tally, key=tally.get) if tally else ""


@dataclass
class PlayResult:
    device: str = ""
    kind: str = "controller"
    minutes: float = 0.0
    buckets: list[Bucket] = field(default_factory=list)
    total_reports: int = 0
    total_dev_missed: int = 0
    dev_jumps: int = 0
    dev_checked: int = 0
    total_gaps: int = 0
    gap_threshold_ms: float = 2.0
    worst_gap_ms: float = 0.0
    disconnects: int = 0
    dev_state: str = "off"
    marks: int = 0
    marks_with_device_loss: int = 0
    marks_with_host_gap: int = 0
    marks_clean: int = 0
    host_stall_pct: float = 0.0     # PollBench itself was held up
    yielded_priority: bool = False  # --yield-priority


def correlate_marks(marks: list[int], gap_events: list[tuple[int, int]],
                    miss_events: list[int]) -> tuple[int, int, int]:
    """(near a lost report, near a long gap, neither) for the lag marks."""
    lost = gap = clean = 0
    for m in marks:
        lo, hi = m - MARK_WINDOW_NS, m + MARK_WINDOW_NS
        if any(lo <= t <= hi for t in miss_events):
            lost += 1
        elif any(g1 >= lo and g0 <= hi for g0, g1 in gap_events):
            gap += 1
        else:
            clean += 1
    return lost, gap, clean


def fmt_minutes(m: float) -> str:
    """'18 s', '7.5 min', '63 min': never rounded to something misleading."""
    if m < 1.0:
        return f"{m * 60:.0f} s"
    return f"{m:.1f} min" if m < 10.0 else f"{m:.0f} min"


def marks_note(r: PlayResult) -> str:
    """What was measured around the moments the player marked."""
    if not r.marks:
        return ""
    if r.marks_clean == r.marks:
        return (
            f" At {plural(r.marks, 'moment')} you marked, reports arrived normally. "
            "What you felt probably came from the game, the graphics card, the "
            "screen or the network."
        )
    bits = []
    if r.marks_with_device_loss:
        bits.append(f"{r.marks_with_device_loss} near lost reports")
    if r.marks_with_host_gap:
        bits.append(f"{r.marks_with_host_gap} near a long gap")
    if r.marks_clean:
        bits.append(f"{r.marks_clean} with nothing unusual")
    return f" Of {plural(r.marks, 'moment')} you marked: " + ", ".join(bits) + "."


def play_verdict(r: PlayResult) -> tuple[str, str]:
    """(style, sentence) for a play session."""
    if r.total_reports < MIN_INTERVALS:
        return "yellow", (
            "NOT ENOUGH DATA: hardly any reports arrived. Was the controller "
            "connected and in use? A remapping tool can also keep it for itself."
        )
    dur = fmt_minutes(r.minutes)
    notes = marks_note(r)

    if r.dev_state == "active" and r.dev_checked:
        if not r.total_dev_missed and not r.dev_jumps:
            return "green", (
                f"NOTHING LOST in {dur} of play: by the controller's own counter, none "
                f"of {r.dev_checked:,} checked reports went missing.{notes}"
            )
        lost = loss_text(r.total_dev_missed, r.dev_jumps, r.dev_checked)
        # A reader that isn't woken in time loses reports exactly like a bad
        # cable. Never send someone to buy a cable for that.
        if r.yielded_priority:
            return "yellow", (
                f"NO CLEAR RESULT: {lost}. With --yield-priority PollBench itself can "
                f"lose reports, so this may not be your hardware. Run it again without "
                f"that option.{notes}"
            )
        if r.host_stall_pct > 1.0:
            return "yellow", (
                f"NO CLEAR RESULT: {lost}. PollBench was held up for "
                f"{r.host_stall_pct:.1f} % of the time, which loses reports too, so "
                f"this may not be your hardware. Try again with fewer programs "
                f"open.{notes}"
            )
        advice = ("This is Bluetooth: try a USB cable."
                  if r.kind == "bluetooth" else
                  "Try a port directly on the PC, another cable and no hub.")
        return "red", (
            f"REPORTS WERE LOST: {lost}, in {dur}. PollBench itself kept up. {advice} "
            f"The table shows when it happened.{notes}"
        )

    text = (
        f"{r.total_reports:,} REPORTS in {dur}, {plural(r.total_gaps, 'gap')} over "
        f"{r.gap_threshold_ms:.1f} ms, the longest {r.worst_gap_ms:.1f} ms. This "
        "controller has no counter PollBench can use, so it can't tell lost reports "
        "from late ones. Many controllers also pause whenever you hold still."
    )
    if r.yielded_priority:
        text += " With --yield-priority some of the gaps can be PollBench's own."
    return "yellow", text + notes


def run_play(info, expect, minutes, session_name, console, inproc=False,
             yield_priority=False) -> int:
    """Record until Ctrl+C, `pollbench stop` or `minutes`, then report."""
    from . import sessions
    from .acquisition import ProcSource
    from .canary import Canary
    from .headless import take_all
    from .reader import HidReader
    from .stats import Engine

    sys.setswitchinterval(0.0002)
    source = (HidReader(info) if inproc else
              ProcSource(info, priority="yield" if yield_priority else "measure"))
    canary = Canary()
    engine = Engine(retain_intervals=False)
    marker = LagMarker()
    marker.start()
    marker.ready.wait(2.0)

    console.print(f"[bold green]Recording[/] {info.label}. Go and play.", highlight=False)
    if marker.hotkey:
        console.print(f"Press [bold]{marker.hotkey}[/] in the game whenever it feels "
                      "laggy. The report shows what was measured then.")
    else:
        console.print("[yellow]No key for marking lag: other programs use all the "
                      "candidates. Recording works anyway.[/]")
    console.print("When you are done, press Ctrl+C here or run 'pollbench stop' in "
                  "another window.\n")

    buckets: list[Bucket] = [Bucket(clock=f"{datetime.now():%H:%M}")]
    gap_events: list[tuple[int, int]] = []
    miss_events: list[int] = []
    disconnects = 0
    prev_lost = (0, 0)
    prev_status = "starting"
    error = ""

    clear_stop_request()  # an old one must not end this session at once
    canary.start()
    start_ns = time.perf_counter_ns()  # the clock the marks use
    t0 = time.perf_counter()
    next_check = next_app_sample = t0
    try:
        source.start()
        while True:
            now = time.perf_counter()
            if minutes and now >= t0 + minutes * 60:
                break

            index = int((now - t0) / BUCKET_S)
            while len(buckets) <= index:
                buckets.append(Bucket(index=len(buckets), clock=f"{datetime.now():%H:%M}"))
            b = buckets[-1]

            batch = take_all(source.queue)
            for start, end in engine.feed(batch):
                b.gaps += 1
                b.max_gap_ns = max(b.max_gap_ns, end - start)
                gap_events.append((start, end))
            b.reports += sum(item is not None for item in batch)

            lost = (engine.dev.missed, engine.dev.jumps)
            if lost != prev_lost:
                b.dev_missed += lost[0] - prev_lost[0]
                miss_events.append(time.perf_counter_ns())
                prev_lost = lost

            status = source.status
            if status != prev_status:
                if status == "disconnected":
                    disconnects += 1
                    console.print(f"[yellow]{datetime.now():%H:%M}  Controller gone, "
                                  "waiting for it.[/]", highlight=False)
                elif status == "running" and prev_status == "disconnected":
                    console.print(f"{datetime.now():%H:%M}  Controller is back.",
                                  highlight=False)
                prev_status = status
            if status == "error":
                error = source.status_detail
                break

            if now >= next_app_sample:
                next_app_sample = now + 2.0
                app = foreground_app()
                if app:
                    b.apps[app] = b.apps.get(app, 0) + 1
            if now >= next_check:
                next_check = now + 1.0
                if STOP_FILE.exists():
                    break
            time.sleep(0.05)
    except KeyboardInterrupt:
        pass
    finally:
        elapsed = time.perf_counter() - t0
        clear_stop_request()  # right away: `pollbench stop` waits for this
        canary.stop()
        marker.stop()
        source.stop()

    if error and not engine.n_total:
        raise PollBenchError(error)

    snap = engine.snapshot()
    canary.apply_to(snap)
    lost_marks, gap_marks, clean_marks = correlate_marks(
        marker.marks, gap_events, miss_events)
    r = PlayResult(
        device=info.label,
        kind=source.kind,
        minutes=elapsed / 60.0,
        buckets=buckets,
        total_reports=sum(b.reports for b in buckets),
        total_dev_missed=snap.dev_missed,
        dev_jumps=snap.dev_jumps,
        dev_checked=snap.dev_checked,
        total_gaps=snap.big_gaps,
        gap_threshold_ms=snap.gap_threshold_ms,
        worst_gap_ms=max((b.max_gap_ns for b in buckets), default=0) / 1e6,
        disconnects=disconnects,
        dev_state=snap.dev_state,
        marks=len(marker.marks),
        marks_with_device_loss=lost_marks,
        marks_with_host_gap=gap_marks,
        marks_clean=clean_marks,
        host_stall_pct=snap.host_stall_pct,
        yielded_priority=yield_priority,
    )
    for m in marker.marks:
        idx = bucket_for_mark(m, start_ns, len(buckets))
        if idx is not None:
            buckets[idx].marks += 1

    print_report(r, console)
    if error:
        console.print(f"Recording ended early: {error}", style="red", markup=False)
    if session_name and snap.n_total:
        path = sessions.save_session(session_name, snap, engine.all_intervals,
                                     info.label, expect, source.kind)
        console.print(f"Saved as '{path.stem}' in {tidy_path(path.parent)}", markup=False,
                      highlight=False)
    if error:
        return 2
    return 3 if play_verdict(r)[0] == "red" else 0


def bucket_for_mark(mark_ns: int, start_ns: int, n_buckets: int) -> int | None:
    """The minute a mark belongs to, or None if it is outside the session."""
    idx = math.floor((mark_ns - start_ns) / (BUCKET_S * 1e9))
    return idx if 0 <= idx < n_buckets else None


def print_report(r: PlayResult, console) -> None:
    from rich.table import Table
    from rich.text import Text

    style, text = play_verdict(r)
    counted = r.dev_state == "active"
    shown = [b for b in r.buckets if b.reports or b.marks]

    console.print()
    console.print(Text(f"{r.device}, {fmt_minutes(r.minutes)} of play", style="bold"))
    if shown:
        t = Table()
        t.add_column("Time", no_wrap=True)
        t.add_column("In front", overflow="ellipsis", no_wrap=True)
        t.add_column("Reports", justify="right")
        t.add_column("Lost", justify="right")
        t.add_column("Long gaps", justify="right")
        t.add_column("Longest", justify="right", no_wrap=True)
        t.add_column("Your marks", justify="right")
        for b in shown[:MAX_ROWS]:
            lost = Text(f"{b.dev_missed:,}", style="bold red" if b.dev_missed else "")
            t.add_row(b.clock, Text(b.top_app() or "-"), f"{b.reports:,}",
                      lost if counted else "?", f"{b.gaps:,}",
                      f"{b.max_gap_ns / 1e6:,.1f} ms" if b.max_gap_ns else "-",
                      str(b.marks) if b.marks else "")
        console.print(t)
        if len(shown) > MAX_ROWS:
            console.print(f"({len(shown) - MAX_ROWS} more minutes not shown)")
    if r.disconnects:
        console.print(f"The controller was gone {plural(r.disconnects, 'time')}.")
    console.print(Text(text, style=f"bold {style}"))

    if r.total_dev_missed:
        during = dominant_app(r.buckets, only_with_loss=True)
        overall = dominant_app(r.buckets)
        if during and during != overall:
            console.print(Text(
                f"The losses happened mostly while {during} was in front, not {overall}. "
                "Switching or closing programs can cause that."))
    if shown and not dominant_app(r.buckets):
        console.print("Windows did not say which program was in front, so that column "
                      "is empty.", style="dim")
