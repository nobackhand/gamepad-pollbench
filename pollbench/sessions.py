"""Saved sessions in .pollbench/sessions in your home folder.

    <name>.json            the numbers
    <name>.intervals.csv   every interval in ns, one per line
"""

from __future__ import annotations

import json
import shutil
from array import array
from datetime import datetime
from pathlib import Path

from .stats import Snapshot, verdict_full
from .system import PollBenchError, tidy_path

SESSIONS_DIR = Path.home() / ".pollbench" / "sessions"

# File names Windows keeps for itself.
_RESERVED = {"con", "prn", "aux", "nul",
             *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}

SAVED_FIELDS = (
    "median_hz", "mean_hz", "median_us", "mean_us", "p5_us", "p95_us", "p999_us",
    "jitter_us", "max_gap_ms", "spikes", "big_gaps", "gap_threshold_ms",
    "quiet_periods", "gaps_buffered", "host_overlap", "host_stall_pct",
    "dev_state", "dev_checked", "dev_missed", "dev_jumps",
)


def safe_name(name: str) -> str:
    """The name as a file name. Raises if nothing usable is left."""
    safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in name).strip(".")
    if not safe:
        raise PollBenchError("The session needs a name with letters or digits.")
    if safe.split(".")[0].lower() in _RESERVED:
        safe = "_" + safe
    return safe[:100]


def summarize(snap: Snapshot) -> dict:
    """The part of a Snapshot that is saved and compared."""
    out = {}
    for key in SAVED_FIELDS:
        v = getattr(snap, key)
        out[key] = round(v, 3) if isinstance(v, float) else v
    out["nominal_hz"] = snap.nominal
    out["n_intervals"] = snap.n_total
    return out


def save_session(
    name: str,
    snapshot: Snapshot,
    intervals: array,
    device_label: str,
    expect: int | None,
    kind: str = "controller",
    replace: bool = False,
) -> Path:
    """Save and return the path. An existing name gets a number: test, test-2."""
    SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
    base = name = safe_name(name)
    n = 2
    while not replace and (SESSIONS_DIR / f"{name}.json").exists():
        name = f"{base}-{n}"
        n += 1
    _, text, code = verdict_full(snapshot, expect, kind)
    meta = {
        "name": name,
        "created": datetime.now().isoformat(timespec="seconds"),
        "device": device_label,
        "expect_hz": expect,
        "duration_s": round(snapshot.measured_s, 2),
        "verdict": text,
        "verdict_code": code,
        "summary": summarize(snapshot),
        "raw_intervals": bool(len(intervals)),
    }
    path = SESSIONS_DIR / f"{name}.json"
    path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    if len(intervals):
        with open(SESSIONS_DIR / f"{name}.intervals.csv", "w", newline="") as f:
            f.write("interval_ns\n")
            f.writelines(f"{v}\n" for v in intervals)
    return path


def _read(path: Path) -> dict | None:
    """A session file, or None if it is damaged or something else."""
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        s = d["summary"]
        float(s["median_hz"]), float(s["jitter_us"]), int(s["big_gaps"])
        d["name"], d["device"], d["created"], float(d["duration_s"])
        return d
    except (OSError, ValueError, KeyError, TypeError):
        return None


def load_session(name: str) -> dict:
    path = SESSIONS_DIR / f"{safe_name(name)}.json"
    if not path.exists():
        names = ", ".join(s["name"] for s in list_sessions())
        raise PollBenchError(
            f"There is no session '{name}'. "
            + (f"Saved: {names}." if names else
               "Nothing is saved yet; 'pollbench record NAME' does that.")
        )
    session = _read(path)
    if session is None:
        raise PollBenchError(f"The file of session '{name}' is damaged: {tidy_path(path)}")
    return session


def list_sessions() -> list[dict]:
    if not SESSIONS_DIR.exists():
        return []
    found = [_read(p) for p in sorted(SESSIONS_DIR.glob("*.json"))]
    return [s for s in found if s is not None]


def export_csv(name: str, out_path: Path | None) -> Path:
    session = load_session(name)
    src = SESSIONS_DIR / f"{session['name']}.intervals.csv"
    if not session.get("raw_intervals", True) or not src.exists():
        raise PollBenchError(
            f"Session '{name}' has no single intervals. Play sessions keep only the "
            "numbers, because hours of intervals would fill the disk. "
            "Use 'pollbench record' if you want a CSV."
        )
    dst = out_path or Path.cwd() / f"{session['name']}.csv"
    if dst.exists():
        raise PollBenchError(f"{dst.name} already exists. Choose another file with -o.")
    try:
        shutil.copyfile(src, dst)
    except OSError as e:
        raise PollBenchError(f"Could not write {tidy_path(dst)}: {e.strerror}.") from None
    return dst
