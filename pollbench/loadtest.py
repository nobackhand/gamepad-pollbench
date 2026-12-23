"""loadtest: does the rate hold while the PC is busy?

Two measurements: first with the PC as it is, then with half of the processor
cores kept fully busy. Here the PC is busy on purpose, so the usual "PC too
busy" result doesn't apply. The question is only whether reports still arrive.

This loads the processor only. It is not a stand-in for a real game, which
also uses the graphics card, the disk and the network.
"""

from __future__ import annotations

import json
import time
from datetime import datetime

from . import __version__
from .stats import HOLDING_RATIO, MIN_INTERVALS, Snapshot, fmt_us, loss_text
from .system import PollBenchError

SETTLE_S = 2.0

EXIT_CODES = {"holds": 0, "collapsed": 3, "inconclusive": 6}


def loadtest_verdict(idle: Snapshot, load: Snapshot,
                     expect: int | None) -> tuple[str, str, str]:
    """(style, sentence, code); code: holds | collapsed | inconclusive."""
    if min(idle.n_window, load.n_window) < MIN_INTERVALS:
        return "yellow", (
            "NOT ENOUGH DATA in one of the two parts. If this controller only sends "
            "when something changes, keep a stick moving the whole time."
        ), "inconclusive"

    rates = f"{idle.median_hz:,.0f} Hz before, {load.median_hz:,.0f} Hz under load"
    target = expect or idle.nominal or idle.median_hz
    slower = (load.median_hz < target * HOLDING_RATIO <= idle.median_hz)

    if idle.dev_state == "active" and load.dev_state != "active":
        return "yellow", (
            "NO CLEAR RESULT: the controller's own counter worked before, but not under "
            "load. Run it again; if it repeats, the load disturbs the connection."
        ), "inconclusive"

    if idle.dev_lost:
        return "yellow", (
            "NO CLEAR RESULT: reports already went missing before the load started: "
            f"{loss_text(idle.dev_missed, idle.dev_jumps, idle.dev_checked)}. "
            "Sort that out first (port, hub, cable)."
        ), "inconclusive"
    if load.dev_lost:
        return "red", (
            "LOSES REPORTS UNDER LOAD: "
            f"{loss_text(load.dev_missed, load.dev_jumps, load.dev_checked)}. "
            "None went missing before. PollBench can't tell whether they were lost on "
            "the way or because it wasn't woken in time."
        ), "collapsed"
    if slower:
        return "red", (
            f"SLOWER UNDER LOAD: {rates}. Longest gap {load.max_gap_ms:.1f} ms."
        ), "collapsed"
    if load.median_hz >= idle.median_hz * 0.9:
        text = f"HOLDS UNDER LOAD: {rates}."
        if load.dev_clean and load.dev_checked:
            text += f" None of {load.dev_checked:,} checked reports went missing."
        return "green", text + (
            f" Jitter went from {fmt_us(idle.jitter_us)} to {fmt_us(load.jitter_us)}; "
            "with a busy PC that says nothing about the controller."
        ), "holds"
    return "yellow", (
        f"NO CLEAR RESULT: {rates}. Try longer parts, for example --phase-duration 120."
    ), "inconclusive"


def run_loadtest(info, expect: int | None, phase_s: float, window: int,
                 inproc: bool, json_out: bool, console) -> int:
    from .headless import emit_error, measure_once, snapshot_dict
    from .stress import Stress

    def make_source():
        if inproc:
            from .reader import HidReader
            return HidReader(info)
        from .acquisition import ProcSource
        return ProcSource(info)

    started = datetime.now().isoformat(timespec="seconds")
    stress = Stress()

    def say(text: str) -> None:
        if not json_out:
            console.print(text)

    say(f"Measuring {info.label} twice, {phase_s:g} s each. Ctrl+C stops.")
    try:
        say("1 of 2: the PC as it is ...")
        idle, _ = measure_once(make_source(), phase_s, window)
        say(f"2 of 2: with {stress.workers} processor cores kept busy ...")
        stress.toggle()
        time.sleep(SETTLE_S)
        load, _ = measure_once(make_source(), phase_s, window)
    except KeyboardInterrupt:
        if json_out:
            emit_error("stopped with Ctrl+C")
        else:
            console.print("Stopped. No result without both parts.")
        return 130
    except PollBenchError as e:
        if json_out:
            return emit_error(str(e))
        raise
    finally:
        stress.stop()

    style, text, code = loadtest_verdict(idle, load, expect)

    if json_out:
        print(json.dumps({
            "schema": 1,
            "pollbench": __version__,
            "started": started,
            "device": info.label,
            "expect_hz": expect,
            "phase_duration_s": phase_s,
            "stress_workers": stress.workers,
            "verdict": {"code": code, "style": style, "text": text},
            "phases": {"idle": snapshot_dict(idle), "load": snapshot_dict(load)},
        }))
        return EXIT_CODES[code]

    from rich.table import Table
    from rich.text import Text
    t = Table()
    t.add_column("")
    t.add_column("PC as it is", justify="right")
    t.add_column("PC busy", justify="right")
    for label, show in [
        ("Typical rate", lambda s: f"{s.median_hz:,.0f} Hz"),
        ("Jitter", lambda s: f"± {fmt_us(s.jitter_us)}"),
        ("99.9 % arrive within", lambda s: fmt_us(s.p999_us)),
        ("Longest gap", lambda s: f"{s.max_gap_ms:,.2f} ms"),
        ("Long gaps", lambda s: f"{s.big_gaps:,}"),
        ("Reports measured", lambda s: f"{s.n_total:,}"),
        ("Controller's counter", lambda s: s.dev_line),
    ]:
        t.add_row(label, show(idle), show(load))
    console.print()
    console.print(t)
    console.print(Text(text, style=f"bold {style}"))
    return EXIT_CODES[code]
