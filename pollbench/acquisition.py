"""Reading reports in a process of its own.

The child process only reads reports and takes the time, so drawing the screen
and sorting numbers in the main process can't delay a timestamp. On Windows
perf_counter_ns is the same clock in every process, so the main process can
use the child's times directly.

In the child:
  - One thread at high priority: wait for a report, take the time, append it
    to a local list. Nothing else.
  - A feeder at normal priority sends that list to the main process every
    50 ms. If the main process falls behind, batches are dropped and counted
    instead of holding up the reader.
  - After an unplug the same controller is searched for again, since its path
    may have changed.

Messages to the main process:
  ("ts", seq, [ns | (ns, counter, clock) | None, ...])   None: a break
  ("status", status, detail)
  ("break",)              don't measure across this point
  ("dropped", n)          batches dropped so far
"""

from __future__ import annotations

import multiprocessing
import queue as queue_mod
import signal
import sys
import threading
import time
from collections import deque

from .reader import (
    GONE_HINT,
    READ_TIMEOUT_MS,
    RECONNECT_EVERY_S,
    SILENT_AFTER_NS,
    SILENT_HINT,
    boost_priority,
)

# What Windows always does; asking for it keeps other systems the same.
_mp = multiprocessing.get_context("spawn")

FLUSH_S = 0.05
QUEUE_MAX = 256
LOCAL_MAX = 65536  # about 8 s at 8,000 Hz

COUNTER_PADS = {(0x054C, 0x0CE6), (0x054C, 0x0DF2)}  # DualSense, DualSense Edge


def probe_counter_offset(reports: list) -> int | None:
    """Where the report counter sits, or None.

    The report may or may not start with an ID byte, so try both layouts (7
    with it, 6 without) and only trust a byte that really counts up by one.
    """
    passing = []
    for base in (7, 6):
        ok = 0
        total = 0
        prev = None
        for r in reports:
            if len(r) <= base + 25:
                continue
            v = r[base]
            if prev is not None:
                total += 1
                if (v - prev) & 0xFF == 1:
                    ok += 1
            prev = v
        if total >= 32 and ok / total >= 0.9:
            passing.append(base)
    # If both seem to count, we can't tell which is right: do without.
    return passing[0] if len(passing) == 1 else None


def _read_controller(info, priority: str, local: deque, overflow: dict,
                     set_status, stop) -> None:
    """The high-priority loop: read a report, take the time, append."""
    from .devices import DeviceOpenError, find_again, find_gamepads, open_device

    boost_priority(priority)
    pc = time.perf_counter_ns
    dev = None
    opened_before = False
    silent = False
    last_data = pc()
    probing = (info.vid, info.pid) in COUNTER_PADS
    probe_buf: list = []
    base = None
    while not stop.is_set():
        if dev is None:
            found = find_again(info, find_gamepads())
            if found is None:
                set_status("disconnected", GONE_HINT)
                stop.wait(RECONNECT_EVERY_S)
                continue
            try:
                dev = open_device(found)
            except DeviceOpenError as e:
                if opened_before:
                    # Right after plugging in it is often not ready yet.
                    set_status("disconnected", GONE_HINT)
                else:
                    set_status("error", str(e))
                stop.wait(RECONNECT_EVERY_S)
                continue
            if opened_before:
                local.append(None)  # in line with the times, so nothing spans it
            opened_before = True
            silent = False
            set_status("running")
            last_data = pc()
        try:
            buf = dev.read(64, READ_TIMEOUT_MS)
        except (OSError, ValueError):
            try:
                dev.close()
            except Exception:
                pass
            dev = None
            continue
        if buf:
            ts = pc()
            last_data = ts
            if silent:
                silent = False
                set_status("running")
            if len(local) >= LOCAL_MAX:
                overflow["n"] += 1
            elif base is not None and len(buf) > base + 25:
                clock = (buf[base + 21] | (buf[base + 22] << 8)
                         | (buf[base + 23] << 16) | (buf[base + 24] << 24))
                local.append((ts, buf[base], clock))
            else:
                local.append(ts)
                if probing:
                    probe_buf.append(buf)
                    if len(probe_buf) >= 64:
                        base = probe_counter_offset(probe_buf)
                        probing = False
                        probe_buf.clear()
        elif not silent and pc() - last_data > SILENT_AFTER_NS:
            silent = True
            set_status("silent", SILENT_HINT)
    if dev is not None:
        try:
            dev.close()
        except Exception:
            pass


def _generate(rate: int, local: deque, set_status, stop) -> None:
    """Selftest: made-up reports at an exact rate, paced by watching the clock."""
    boost_priority()
    pc = time.perf_counter_ns
    set_status("running")
    interval = 1e9 / rate
    due = pc() + interval
    while not stop.is_set():
        for _ in range(64):  # asking for `stop` takes longer than one interval may
            while pc() < due:
                pass
            now = pc()
            local.append(now)
            due += interval
            if now - due > 50 * interval:  # far behind: start over from here
                due = now + interval


def reading_process(info, priority: str, data_q, stop) -> None:
    """Child process for a controller, or for the selftest if `info` is a rate."""
    # Ctrl+C reaches every process in the window. The parent decides when to stop.
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    parent = multiprocessing.parent_process()

    local: deque = deque()
    current = {"status": None}
    alive = {"reader": True}
    overflow = {"n": 0}
    dropped = {"n": 0}

    def send(msg) -> bool:
        try:
            data_q.put_nowait(msg)
            return True
        except queue_mod.Full:
            dropped["n"] += 1
            return False

    def set_status(status: str, detail: str = "") -> None:
        if current["status"] != (status, detail) and send(("status", status, detail)):
            current["status"] = (status, detail)

    def guarded() -> None:
        try:
            if isinstance(info, int):
                _generate(info, local, set_status, stop)
            else:
                _read_controller(info, priority, local, overflow, set_status, stop)
        except Exception as e:
            set_status("error", f"Reading stopped: {type(e).__name__}: {e}")
        finally:
            alive["reader"] = False

    # Python's default lets the feeder hold up the reader for 5 ms.
    sys.setswitchinterval(0.0002)
    reader = threading.Thread(target=guarded, daemon=True, name="acq-read")
    reader.start()

    seq = 0
    dropped_sent = 0
    while alive["reader"] and not stop.is_set():
        if parent is not None and not parent.is_alive():
            break  # the main program was killed: don't live on without it
        time.sleep(FLUSH_S)
        # Short, because the reader may have to wait for it.
        batch = [local.popleft() for _ in range(len(local))]
        # The number goes up even if the batch is dropped: that is how the
        # other side notices.
        if batch:
            send(("ts", seq, batch))
            seq += 1
        if overflow["n"]:
            overflow["n"] = 0
            send(("break",))
        if dropped["n"] != dropped_sent and send(("dropped", dropped["n"])):
            dropped_sent = dropped["n"]
    reader.join(timeout=1.0)
    if stop.is_set():
        data_q.cancel_join_thread()  # nobody reads any more; don't wait for it


def apply_message(msg, sink: deque, state: dict) -> None:
    """Handle one message in the main process."""
    kind = msg[0]
    if kind == "ts":
        _, seq, batch = msg
        if seq != state["expected_seq"]:
            sink.append(None)  # a batch is missing: don't invent an interval
            state["lost_batches"] += seq - state["expected_seq"]
        state["expected_seq"] = seq + 1
        sink.extend(batch)
    elif kind == "break":
        sink.append(None)
    elif kind == "status":
        state["status_detail"] = msg[2]
        state["status"] = msg[1]
    elif kind == "dropped":
        state["dropped"] = msg[1]


def fresh_state() -> dict:
    return {"status": "starting", "status_detail": "",
            "expected_seq": 0, "lost_batches": 0, "dropped": 0}


class ProcSource:
    """Same interface as HidReader, but the reading happens in a child process."""

    def __init__(self, info, priority: str = "measure") -> None:
        kind = "bluetooth" if info.connection == "Bluetooth" else "controller"
        self._setup(info, info.label, kind, priority)

    def _setup(self, info, label: str, kind: str, priority: str = "measure") -> None:
        self.info = info
        self.priority = priority
        self.queue: deque = deque()
        self.device_label = label
        self.kind = kind
        self._state = fresh_state()
        self._halt = _mp.Event()
        self._proc = None
        self._mpq = _mp.Queue(maxsize=QUEUE_MAX)

    @property
    def status(self) -> str:
        return self._state["status"]

    @property
    def status_detail(self) -> str:
        return self._state["status_detail"]

    def start(self) -> None:
        self._proc = _mp.Process(
            target=reading_process,
            args=(self.info, self.priority, self._mpq, self._halt),
            daemon=True,
            name="pollbench-acq",
        )
        self._proc.start()
        threading.Thread(target=self._drain_loop, daemon=True,
                         name="pollbench-drain").start()

    def _drain_loop(self) -> None:
        while not self._halt.is_set():
            try:
                msg = self._mpq.get(timeout=0.25)
            except queue_mod.Empty:
                if not self._proc.is_alive() and self.status != "error":
                    self._state["status_detail"] = (
                        "The reading process ended unexpectedly. "
                        "Try again with --inproc, which does without it."
                    )
                    self._state["status"] = "error"
                    return
                continue
            except (OSError, EOFError, ValueError):
                return  # shutting down
            apply_message(msg, self.queue, self._state)

    def stop(self) -> None:
        self._halt.set()
        if self._proc is not None:
            self._proc.join(timeout=3.0)
            if self._proc.is_alive():
                self._proc.terminate()
        self._mpq.cancel_join_thread()


class SelftestSource(ProcSource):
    """Made-up reports, sent the same way as real ones."""

    def __init__(self, rate: int) -> None:
        self._setup(rate, f"Selftest at {rate:,} Hz", "selftest")
