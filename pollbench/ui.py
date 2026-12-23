"""The live screen and the summary after it."""

from __future__ import annotations

import sys
import time
from datetime import datetime

import pyfiglet
from rich.console import Console, Group
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from . import sessions
from .canary import Canary
from .compare import compare_sessions, snapshot_to_session
from .headless import Countdown, take_all
from .keys import Keys
from .stats import MIN_INTERVALS, Engine, Snapshot, fmt_us, verdict
from .stress import Stress
from .system import PollBenchError, tidy_path

REFRESH_HZ = 10
WIDE = 96        # from here on, numbers and chart fit side by side
STATS_WIDTH = 48

# Upper edges in µs, about a factor of 1.4 apart, with the rate that belongs there.
BUCKETS = [
    (70, ""),
    (100, ""),
    (141, "8,000 Hz"),
    (200, ""),
    (283, "4,000 Hz"),
    (400, ""),
    (566, "2,000 Hz"),
    (800, ""),
    (1131, "1,000 Hz"),
    (1600, ""),
    (2263, "500 Hz"),
    (4525, "250 Hz"),
    (9051, "125 Hz"),
    (float("inf"), ""),
]

STATUS = {
    "running": ("bold green", "MEASURING"),
    "starting": ("yellow", "STARTING"),
    "silent": ("bold yellow", "NO REPORTS"),
    "disconnected": ("bold red", "UNPLUGGED"),
    "paused": ("yellow", "PAUSED"),
    "error": ("bold red", "ERROR"),
}

KEYS_HELP = ("space pause   r start over   s save   c keep the CPU busy (test)   q quit")


RATE_WORDS = {
    125: "the slowest usual rate",
    250: "normal for many controllers",
    500: "quick",
    1000: "fast",
}


def in_words(snap: Snapshot) -> str:
    """What the big number means."""
    if not snap.n_window:
        return ""
    text = f"a new report every {fmt_us(snap.median_us)}"
    if snap.nominal:
        text += f": {RATE_WORDS.get(snap.nominal, 'very fast')}"
    return text


def histogram(snap: Snapshot, width: int) -> Table:
    """How often each time between two reports occurred."""
    counts = [0] * len(BUCKETS)
    i = 0
    for v in snap.window_intervals:  # sorted
        while v >= BUCKETS[i][0] * 1000:
            i += 1
        counts[i] += 1
    peak = max(counts) or 1
    bar_width = max(4, width - 30)
    t = Table(show_header=False, box=None, pad_edge=False, padding=(0, 1))
    t.add_column(justify="right", style="dim", no_wrap=True)
    t.add_column(style="dim", no_wrap=True, min_width=8)
    t.add_column(no_wrap=True, min_width=bar_width)
    t.add_column(justify="right", style="dim", no_wrap=True)
    low = 0
    for (high, rate), c in zip(BUCKETS, counts):
        label = f"{low}–{high} µs" if high != float("inf") else f"over {low} µs"
        bar = "█" * max(1, round(bar_width * c / peak)) if c else ""
        t.add_row(label, rate, Text(bar, style="cyan" if high != float("inf") else "red"),
                  f"{c:,}" if c else "")
        low = high
    return t


def stats_table(snap: Snapshot, expect: int | None) -> Table:
    t = Table(show_header=False, box=None, pad_edge=False, padding=(0, 1))
    t.add_column(style="dim", no_wrap=True)
    t.add_column(justify="right", no_wrap=True)
    has_data = bool(snap.n_window)

    def row(label: str, value: str, needs_data: bool = True) -> None:
        t.add_row(label, value if has_data or not needs_data else "-")

    if expect:
        row("Expected rate", f"{expect:,} Hz", needs_data=False)
    row("Average rate", f"{snap.mean_hz:,.0f} Hz")
    row("Between reports", fmt_us(snap.median_us))
    row("Jitter", f"± {fmt_us(snap.jitter_us)}")
    row("99.9 % arrive within", fmt_us(snap.p999_us))
    row(f"Gaps over {snap.gap_threshold_ms:.1f} ms", f"{snap.big_gaps:,}")
    row("Longest gap", f"{snap.max_gap_ms:,.2f} ms")
    if snap.dev_state != "off":
        row("Controller's counter", snap.dev_line, needs_data=False)
    row("PC held up", f"{snap.host_stall_pct:.2f} % of the time", needs_data=False)
    row("Reports measured", f"{snap.n_total:,}", needs_data=False)
    return t


def baseline_text(snap: Snapshot, baseline: dict, device_label: str, expect) -> Text:
    s = baseline["summary"]
    minutes = max(float(baseline["duration_s"]) / 60.0, 1e-9)
    text = Text(f"{s['median_hz']:,.0f} Hz, jitter ± {fmt_us(s['jitter_us'])}, "
                f"{s['big_gaps'] / minutes:.1f} long gaps per minute\n", style="dim")
    if snap.measured_s < 30 or snap.n_window < 1000:
        text.append("Comparing after 30 s of data.", style="dim")
        return text
    live = snapshot_to_session("this run", snap, device_label, expect)
    text.append(compare_sessions(live, baseline, live=True)[1], style="bold")
    if baseline["device"] != device_label:
        text.append(f" Careful: that was another device, {baseline['device']}.")
    return text


def render(console: Console, source, snap: Snapshot, expect, session_name, stress_on: bool,
           paused: bool, message: str, baseline: dict | None = None, note: str = "") -> Group:
    """The whole screen, reduced step by step until it fits the window."""
    width, height = console.size
    status = "paused" if paused else source.status
    style, badge = STATUS[status]

    head = Text(no_wrap=True, overflow="ellipsis")
    head.append(" PollBench ", style="bold reverse")
    head.append(f" {badge} ", style=style)
    head.append(f" {source.device_label}")
    if source.kind == "bluetooth":
        head.append(", Bluetooth")
    head.append(f"  {snap.measured_s:,.0f} s", style="dim")
    if session_name:
        head.append(f"  recording '{session_name}'")
    if stress_on:
        head.append("  CPU KEPT BUSY", style="bold red")

    rate = f"{snap.median_hz:,.0f} Hz" if snap.n_window else "-- Hz"
    rate_style = "bold green" if snap.n_window else "dim"
    every = in_words(snap)
    small_rate = Text(f"{rate}  {every}", style=rate_style)
    art = pyfiglet.figlet_format(rate, font="standard", width=200).rstrip("\n")
    art_width = max(len(line) for line in art.splitlines())
    big_rate = Group(Text(art, style=rate_style, no_wrap=True), Text(every, style="dim"))

    v_style, v_text = verdict(snap, expect, source.kind)
    top = [head]
    middle = []
    if source.status_detail and status in ("silent", "disconnected", "error"):
        middle.append(Panel(Text(source.status_detail), border_style=style.split()[-1]))
    middle.append(Panel(Text(v_text, style=f"bold {v_style}"), title="Verdict",
                        border_style=v_style))
    if baseline is not None:
        middle.append(Panel(baseline_text(snap, baseline, source.device_label, expect),
                            title=Text(f"Compared with '{baseline['name']}'")))
    end = [Text(m) for m in (note, message) if m]
    end.append(Text(KEYS_HELP, style="dim"))

    stats = Panel(stats_table(snap, expect), title="Numbers", border_style="dim")
    if width >= WIDE:
        both = Table.grid(padding=(0, 1))
        both.add_column(width=STATS_WIDTH)
        both.add_column()
        both.add_row(stats, Panel(histogram(snap, width - STATS_WIDTH - 6),
                                  title="Time between reports", border_style="dim"))
        details = [[both], [stats], []]
    else:
        chart = Panel(histogram(snap, width - 5), title="Time between reports",
                      border_style="dim")
        details = [[stats, chart], [stats], []]
    rates = [big_rate, small_rate] if art_width < width else [small_rate]

    for detail in details:
        for r in rates:
            parts = [*top, r, *middle, *detail, *end]
            lines = sum(len(console.render_lines(p, pad=False)) for p in parts)
            if lines <= height:
                return Group(*parts)
    tiny = [*top, small_rate, Text(v_text, style=v_style), Text("q quit", style="dim")]
    if sum(len(console.render_lines(p, pad=False)) for p in tiny) > height:
        del tiny[2]
    return Group(*tiny)


def print_summary(console: Console, source, snap: Snapshot, expect) -> None:
    enough = snap.n_window >= MIN_INTERVALS
    rate = f"{snap.median_hz:,.0f} Hz" if enough else "no result"
    console.print()
    console.print(Text(f"{source.device_label}: {rate}", style="bold"))
    if enough:
        console.print(f"That is {in_words(snap)}.", highlight=False)
        console.print(
            f"Measured for {snap.measured_s:,.0f} s. Jitter ± {fmt_us(snap.jitter_us)}, "
            f"99.9 % arrive within {fmt_us(snap.p999_us)}, longest gap "
            f"{snap.max_gap_ms:,.2f} ms.", highlight=False)
    style, text = verdict(snap, expect, source.kind)
    console.print(Text(text, style=f"bold {style}"))
    if not enough:
        console.print(source.status_detail or "Measure for at least 5 seconds.",
                      markup=False)


def run_dashboard(
    source,
    expect: int | None = None,
    session_name: str | None = None,
    duration: float | None = None,
    window: int = 16384,
    baseline: dict | None = None,
    note: str = "",
) -> int:
    """Measure with a live screen until q, Ctrl+C or `duration`. With a
    session_name the result is saved at the end."""
    # Python's default lets drawing hold up the reading thread for 5 ms, which
    # would look like jitter.
    sys.setswitchinterval(0.0002)
    console = Console()
    screen = console.is_terminal and not console.is_dumb_terminal
    engine = Engine(window=window)
    canary = Canary()
    stress = Stress()
    paused = False
    message = ""
    saved_as: str | None = None
    if note:
        console.print(Text(note))
    if not screen:
        print("Measuring" + (f" for {duration:g} s" if duration else "; Ctrl+C stops")
              + " ...", file=sys.stderr)

    def take_snapshot(whole_run: bool = False) -> Snapshot:
        snap = engine.snapshot(whole_run)
        canary.apply_to(snap)
        return snap

    def save(snap: Snapshot) -> str:
        nonlocal saved_as
        if not snap.n_total:
            return "Nothing to save: no reports were measured."
        name = saved_as or session_name or f"session-{datetime.now():%Y%m%d-%H%M%S}"
        path = sessions.save_session(
            name, snap, engine.all_intervals, source.device_label, expect,
            source.kind, replace=saved_as is not None)
        saved_as = path.stem
        return f"Saved as '{saved_as}' in {tidy_path(path.parent)}"

    def draw():
        return render(console, source, take_snapshot(), expect, session_name, stress.on,
                      paused, message, baseline, note)

    def loop(show, poll) -> None:
        nonlocal paused, message, saved_as
        countdown = Countdown(duration)
        while not countdown.over(source.status):
            batch = take_all(source.queue)
            if not paused:
                engine.feed(batch)
            for key in poll():
                if key == "q":
                    return
                if key == " ":
                    paused = not paused
                    engine.break_continuity()
                elif key == "r":
                    engine.reset()
                    message = "Started over."
                elif key == "s":
                    message = save(take_snapshot(whole_run=True))
                elif key == "c":
                    stress.toggle()
            if source.status == "error":
                return
            show()
            time.sleep(1.0 / REFRESH_HZ)
        if not paused:
            engine.feed(take_all(source.queue))

    try:
        canary.start()
        source.start()
        if screen:
            with Keys() as keys, Live(draw(), console=console, screen=True,
                                      auto_refresh=False) as live:
                loop(lambda: live.update(draw(), refresh=True), keys.poll)
        else:
            loop(lambda: None, lambda: [])
    except KeyboardInterrupt:
        pass
    finally:
        canary.stop()
        stress.stop()
        source.stop()

    if source.status == "error" and not engine.n_total:
        raise PollBenchError(source.status_detail)

    snap = take_snapshot(whole_run=True)
    print_summary(console, source, snap, expect)
    if source.status == "error":
        console.print(f"The measurement ended early: {source.status_detail}",
                      style="red", markup=False)
    if baseline is not None and snap.n_window >= MIN_INTERVALS:
        this_run = snapshot_to_session("this run", snap, source.device_label, expect)
        console.print(Text(f"Compared with '{baseline['name']}': "
                           + compare_sessions(this_run, baseline)[1]))
    if session_name:
        console.print(save(snap), markup=False, highlight=False)
    elif saved_as:
        console.print(f"Saved as '{saved_as}'.", markup=False, highlight=False)
    return 2 if source.status == "error" else 0
