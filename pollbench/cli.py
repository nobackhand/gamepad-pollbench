"""The command line."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from rich.console import Console
from rich.table import Table
from rich.text import Text

from . import __version__, system
from .stats import MIN_INTERVALS
from .system import PollBenchError, tidy_path

OVERVIEW = """\
PollBench measures how fast a game controller really reports to this PC.

  pollbench                    measure the connected controller, live
  pollbench list               show connected controllers
  pollbench record NAME        measure and save the result under a name
  pollbench diff A B           compare two saved results
  pollbench play               measure while you play, report afterwards
  pollbench stop               finish a 'play' running in another window
  pollbench loadtest           does the rate hold while the PC is busy?
  pollbench mouse              measure a mouse
  pollbench sessions           show saved results
  pollbench export NAME        write every interval of a saved result as CSV
  pollbench selftest           check PollBench and this PC, no controller needed

'pollbench COMMAND --help' shows the options of a command.
'pollbench --expect 1000' measures and checks against the rate you expect.
"""

COMMANDS = {"live", "record", "diff", "export", "list", "sessions", "mouse",
            "selftest", "loadtest", "play", "stop"}

# These read input devices or belong to something that does.
NEEDS_WINDOWS = COMMANDS - {"diff", "export", "sessions", "selftest"}


def _number(kind, low, high, what):
    def parse(text: str):
        try:
            value = kind(text)
        except ValueError:
            value = None
        if value is None or not low <= value <= high:
            raise argparse.ArgumentTypeError(f"'{text}' is not {what}")
        return value
    return parse


_hz = _number(int, 1, 100_000, "a rate in Hz, for example 1000")
_seconds = _number(float, 0.1, 1e7, "a number of seconds (0.1 or more)")
_minutes = _number(float, 0.01, 1e6, "a number of minutes")
_window = _number(int, MIN_INTERVALS, 10_000_000,
                  f"a number of reports ({MIN_INTERVALS} or more)")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="pollbench")
    sub = p.add_subparsers(dest="cmd", required=True, metavar="COMMAND")

    def command(name: str, text: str):
        return sub.add_parser(name, help=text, description=text)

    def expect_opt(sp) -> None:
        sp.add_argument("--expect", type=_hz, metavar="HZ",
                        help="the rate you expect, for example 1000")

    def device_opt(sp) -> None:
        sp.add_argument("--device", metavar="NUMBER|VID:PID",
                        help="which controller, from 'pollbench list'")

    def inproc_opt(sp) -> None:
        sp.add_argument("--inproc", action="store_true",
                        help="don't use a separate process for reading "
                             "(for troubleshooting, less precise)")

    def window_opt(sp) -> None:
        sp.add_argument("--window", type=_window, default=16384, metavar="N",
                        help="the live numbers cover the last N reports (default 16384)")

    def json_opt(sp, extra: str = "") -> None:
        sp.add_argument("--json", action="store_true", dest="json_out",
                        help="for scripts: print one JSON object and nothing else" + extra)

    def duration_opt(sp, **kw) -> None:
        sp.add_argument("--duration", type=_seconds, metavar="SEC",
                        help=kw.pop("help", "stop by itself after SEC seconds"), **kw)

    def measure_opts(sp) -> None:
        expect_opt(sp)
        device_opt(sp)
        duration_opt(sp)
        sp.add_argument("--baseline", metavar="SESSION",
                        help="compare with a saved session while measuring")
        window_opt(sp)
        inproc_opt(sp)
        json_opt(sp, " (needs --duration)")

    measure_opts(command("live", "Measure a controller with a live screen."))
    sp = command("record", "Measure a controller and save the result.")
    sp.add_argument("name", help="name for the result, for example front-port")
    measure_opts(sp)

    sp = command("diff", "Compare two saved results.")
    sp.add_argument("a", metavar="A")
    sp.add_argument("b", metavar="B")

    sp = command("export", "Write every interval of a saved result to a CSV file.")
    sp.add_argument("name", metavar="NAME")
    sp.add_argument("-o", "--out", type=Path, metavar="FILE",
                    help="where to (default: NAME.csv in this folder)")

    sp = command("list", "Show connected controllers.")
    sp.add_argument("--all", action="store_true",
                    help="show every input device Windows reports")

    command("sessions", "Show saved results.")

    sp = command("mouse", "Measure a mouse. Keep it moving.")
    expect_opt(sp)
    duration_opt(sp)
    window_opt(sp)
    sp.add_argument("--record", metavar="NAME", help="save the result under this name")

    sp = command("selftest", "Check PollBench and this PC with made-up reports.")
    sp.add_argument("--rate", type=_number(int, 50, 20_000, "a rate from 50 to 20000"),
                    default=8000, metavar="HZ", help="reports per second (default 8000)")
    duration_opt(sp, default=5.0, help="how long (default 5)")

    sp = command("play", "Measure while you play. Ctrl+C or 'pollbench stop' ends it "
                         "and shows the report.")
    sp.add_argument("name", nargs="?", help="save the result under this name")
    expect_opt(sp)
    sp.add_argument("--minutes", type=_minutes, metavar="MIN",
                    help="stop by itself after MIN minutes")
    device_opt(sp)
    inproc_opt(sp)
    sp.add_argument("--yield-priority", action="store_true",
                    help="let the game interrupt PollBench. Then PollBench can lose "
                         "reports itself, so losses are not blamed on your hardware. "
                         "Not recommended")

    command("stop", "Finish a 'play' session that runs in another window.")

    sp = command("loadtest", "Measure twice, the second time with half of the "
                             "processor cores kept busy.")
    expect_opt(sp)
    sp.add_argument("--phase-duration", type=_seconds, default=30.0, metavar="SEC",
                    help="seconds for each of the two parts (default 30)")
    device_opt(sp)
    window_opt(sp)
    inproc_opt(sp)
    json_opt(sp)
    return p


def main(argv: list[str] | None = None) -> int:
    system.prepare_output()
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in ("-h", "--help", "help"):
        print(OVERVIEW, end="")
        return 0
    if argv and argv[0] == "--version":
        print(f"PollBench {__version__}")
        return 0
    if not argv or argv[0].startswith("-"):
        argv.insert(0, "live")

    parser = build_parser()
    if argv[0] not in COMMANDS:
        print(f"pollbench: there is no command '{argv[0]}'.\n", file=sys.stderr)
        print(OVERVIEW, end="", file=sys.stderr)
        return 2
    args = parser.parse_args(argv)
    json_out = getattr(args, "json_out", False)
    console = Console()
    try:
        if args.cmd in NEEDS_WINDOWS and not system.WINDOWS:
            raise PollBenchError(system.not_windows_message())
        return _dispatch(args, console)
    except PollBenchError as e:
        if json_out:
            from .headless import emit_error
            return emit_error(str(e))
        console.print(str(e), style="red", markup=False, highlight=False)
        return 2
    except KeyboardInterrupt:
        return 130


def _dispatch(args, console: Console) -> int:
    from . import sessions as sess

    if args.cmd == "list":
        return _list(args.all, console)
    if args.cmd == "sessions":
        return _sessions(console)
    if args.cmd == "diff":
        return _diff(args.a, args.b, console)
    if args.cmd == "export":
        path = sess.export_csv(args.name, args.out)
        console.print(f"Written: {tidy_path(path)}", markup=False, highlight=False)
        return 0
    if args.cmd == "stop":
        from .play import request_stop
        if request_stop():
            console.print("The play session is finishing. Its report appears in its "
                          "own window.")
            return 0
        console.print("No play session is running.")
        return 1

    if args.cmd == "selftest":
        from .acquisition import SelftestSource
        from .ui import run_dashboard
        return run_dashboard(SelftestSource(args.rate), expect=args.rate,
                             duration=args.duration)
    if args.cmd == "mouse":
        from .mouse import MouseReader
        from .ui import run_dashboard
        if args.record:
            sess.safe_name(args.record)
        return run_dashboard(MouseReader(), expect=args.expect, session_name=args.record,
                             duration=args.duration, window=args.window)

    # Everything below reads a controller. Check what was typed before measuring.
    name = getattr(args, "name", None)
    if name is not None:
        sess.safe_name(name)
    baseline = None
    if getattr(args, "baseline", None):
        baseline = sess.load_session(args.baseline)
    if args.cmd in ("live", "record") and args.json_out and args.duration is None:
        raise PollBenchError("--json needs --duration, so that it ends by itself.")

    from .devices import pick_device
    info = pick_device(args.device)

    if args.cmd == "play":
        from .play import run_play
        if info.note:
            console.print(Text(info.note))
        return run_play(info, args.expect, args.minutes, name, console,
                        inproc=args.inproc, yield_priority=args.yield_priority)
    if args.cmd == "loadtest":
        from .loadtest import run_loadtest
        if info.note and not args.json_out:
            console.print(Text(info.note))
        return run_loadtest(info, args.expect, args.phase_duration, args.window,
                            args.inproc, args.json_out, console)

    if args.inproc:
        from .reader import HidReader
        source = HidReader(info)
    else:
        from .acquisition import ProcSource
        source = ProcSource(info)
    if args.json_out:
        from .headless import run_headless
        return run_headless(source, args.expect, args.duration, args.window, name)
    from .ui import run_dashboard
    return run_dashboard(source, expect=args.expect, session_name=name,
                         duration=args.duration, window=args.window,
                         baseline=baseline, note=info.note)


def _list(show_all: bool, console: Console) -> int:
    from .devices import find_gamepads, is_gamepad
    found = find_gamepads(include_all=show_all)
    if not found:
        console.print("No controller found. Is it plugged in and switched on? "
                      "DS4Windows or HidHide can also hide it.\n"
                      "'pollbench list --all' shows every input device.", style="yellow")
        return 1
    t = Table()
    t.add_column("Number", justify="right")
    t.add_column("Name")
    t.add_column("ID (VID:PID)", no_wrap=True)
    t.add_column("Connection")
    # Controllers come first, so their numbers are the same with and without --all.
    for i, d in enumerate(found):
        t.add_row(str(i) if is_gamepad(d) else "-", Text(d.name),
                  f"{d.vid:04X}:{d.pid:04X}", d.connection or "?")
    console.print(t)
    if show_all:
        console.print("Only devices with a number are controllers PollBench can measure.",
                      style="dim")
    return 0


VERDICT_WORDS = {
    "holding": ("good", "green"),
    "not_holding": ("problem", "red"),
    "unstable": ("uneven", "yellow"),
    "contaminated": ("PC too busy", "yellow"),
    "insufficient": ("not enough data", "yellow"),
}


def _sessions(console: Console) -> int:
    from . import sessions as sess
    rows = sess.list_sessions()
    if not rows:
        console.print("Nothing is saved yet. 'pollbench record NAME' does that.")
        return 0
    t = Table()
    t.add_column("Name", overflow="fold")
    t.add_column("Date", no_wrap=True)
    t.add_column("Device")
    t.add_column("Rate", justify="right", no_wrap=True)
    t.add_column("Jitter", justify="right", no_wrap=True)
    t.add_column("Long gaps", justify="right")
    t.add_column("Result")
    for m in rows:
        s = m["summary"]
        word, style = VERDICT_WORDS.get(m.get("verdict_code"), ("?", ""))
        t.add_row(m["name"], m["created"][:10],
                  Text(m["device"].rsplit(" (", 1)[0]),
                  f"{s['median_hz']:,.0f} Hz", f"± {s['jitter_us']:,.0f} µs",
                  f"{s['big_gaps']:,}", Text(word, style=style))
    console.print(t)
    console.print(f"Files: {tidy_path(sess.SESSIONS_DIR)}", style="dim", markup=False,
                  highlight=False)
    return 0


def _diff(a_name: str, b_name: str, console: Console) -> int:
    from . import sessions as sess
    from .compare import compare_sessions
    a, b = sess.load_session(a_name), sess.load_session(b_name)
    rows, overall = compare_sessions(a, b)
    t = Table()
    t.add_column("")
    t.add_column(a["name"], justify="right", overflow="fold")
    t.add_column(b["name"], justify="right", overflow="fold")
    t.add_column("Better")
    for r in rows:
        better = ""
        if r.scored:
            better = {"a": a["name"], "b": b["name"], None: "tie"}[r.winner]
        t.add_row(r.label, r.fmt.format(r.a), r.fmt.format(r.b),
                  Text(better, style="green" if r.winner else "dim"))
    console.print(t)
    console.print(Text(overall, style="bold"))
    if a["device"] != b["device"]:
        console.print(Text(f"These are different devices: {a['device']} and {b['device']}."))
    return 0
