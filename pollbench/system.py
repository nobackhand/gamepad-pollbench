"""The few places where the operating system and the terminal matter."""

from __future__ import annotations

import codecs
import platform
import sys
from pathlib import Path

WINDOWS = sys.platform == "win32"


class PollBenchError(Exception):
    """Something the user can act on. The message is shown as it is."""


def not_windows_message() -> str:
    name = {"Darwin": "macOS"}.get(platform.system(), platform.system())
    return (
        f"PollBench can only measure on Windows, and this is {name or 'another system'}.\n"
        "It relies on how Windows delivers and schedules controller reports.\n"
        "These commands do work here: selftest, sessions, diff, export."
    )


def tidy_path(path: Path) -> str:
    """A path for the screen, without the user name when it is in the home folder."""
    try:
        return str(Path("~") / path.relative_to(Path.home()))
    except (ValueError, RuntimeError):
        return str(path)


# Used when the output can't show a character: a file or pipe on Windows is
# often not UTF-8, and a crash or a "?" would be worse than plain letters.
_PLAIN = {
    "µ": "u", "±": "+/-", "–": "-", "—": "-", "…": "...", "·": ".",
    "→": "->", "█": "#", "×": "x", "Δ": "diff", "’": "'",
}


def _plain_letters(err: UnicodeError):
    if not isinstance(err, UnicodeEncodeError):
        raise err
    bad = err.object[err.start:err.end]
    return "".join(_PLAIN.get(c, "?") for c in bad), err.end


codecs.register_error("pollbench_plain", _plain_letters)


def prepare_output() -> None:
    """Make printing safe for terminals and files that are not UTF-8."""
    for stream in (sys.stdout, sys.stderr):
        encoding = (getattr(stream, "encoding", "") or "").lower().replace("-", "")
        if encoding.startswith("utf") or not hasattr(stream, "reconfigure"):
            continue
        if stream.isatty():
            stream.reconfigure(errors="pollbench_plain")
        else:
            stream.reconfigure(encoding="ascii", errors="pollbench_plain")
