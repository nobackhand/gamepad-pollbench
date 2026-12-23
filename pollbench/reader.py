"""Reading reports inside this process (--inproc).

The time is taken the moment a waiting read returns with data, so it says when
a report reached this program. The loop does nothing else per report; all
statistics happen elsewhere.
"""

from __future__ import annotations

import ctypes
import threading
import time
from collections import deque

READ_TIMEOUT_MS = 250
SILENT_AFTER_NS = 1_500_000_000  # no reports for 1.5 s: say so
RECONNECT_EVERY_S = 2.0

SILENT_HINT = (
    "No reports are arriving. Many controllers only send when something changes: "
    "keep a stick moving in slow circles. A wireless one may be asleep: press a button."
)
GONE_HINT = (
    "The controller is gone. Plug it in again or switch it on, and the "
    "measurement continues. The time in between is not counted."
)

THREAD_PRIORITY_ABOVE_NORMAL = 1
THREAD_PRIORITY_TIME_CRITICAL = 15
NORMAL_PRIORITY_CLASS = 0x00000020
HIGH_PRIORITY_CLASS = 0x00000080

PRIORITY_PROFILES = {
    # The reader waits for USB nearly all the time and uses very little CPU, so
    # it can run at high priority. It has to: if it isn't woken in time, the
    # small Windows buffer for reports overflows, and the missing reports look
    # exactly like a bad cable.
    "measure": (HIGH_PRIORITY_CLASS, THREAD_PRIORITY_TIME_CRITICAL),
    # Only on request (play --yield-priority). Switches off hardware verdicts.
    "yield": (NORMAL_PRIORITY_CLASS, THREAD_PRIORITY_ABOVE_NORMAL),
}


def boost_priority(profile: str = "measure") -> bool:
    """Apply a priority profile to this thread and process. Needs no admin rights."""
    try:
        from ctypes import wintypes

        cls, thread_pri = PRIORITY_PROFILES[profile]
        k32 = ctypes.windll.kernel32
        # Handles need explicit types on 64-bit Windows; without them the
        # calls fail silently.
        k32.GetCurrentThread.restype = wintypes.HANDLE
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        k32.SetThreadPriority.argtypes = [wintypes.HANDLE, ctypes.c_int]
        k32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        k32.SetPriorityClass(k32.GetCurrentProcess(), cls)
        return bool(k32.SetThreadPriority(k32.GetCurrentThread(), thread_pri))
    except (AttributeError, ImportError, OSError):
        return False  # not Windows


class HidReader(threading.Thread):
    """Statuses: starting, running, silent, disconnected, error."""

    def __init__(self, info) -> None:
        super().__init__(daemon=True, name="pollbench-reader")
        self.info = info
        self.queue: deque[int | None] = deque()  # None: a break, don't measure across it
        self.status = "starting"
        self.status_detail = ""
        self.device_label = info.label
        self.kind = "bluetooth" if info.connection == "Bluetooth" else "controller"
        self._halt = threading.Event()

    def stop(self) -> None:
        self._halt.set()

    def run(self) -> None:
        from .devices import DeviceOpenError, open_device

        boost_priority()
        try:
            dev = open_device(self.info)
        except DeviceOpenError as e:
            self.status_detail = str(e)
            self.status = "error"
            return

        pc = time.perf_counter_ns
        q = self.queue
        last_data = pc()
        self.status = "running"

        while not self._halt.is_set():
            try:
                buf = dev.read(64, READ_TIMEOUT_MS)
            except (OSError, ValueError):
                dev = self._reconnect()
                if dev is None:
                    return
                last_data = pc()
                continue
            if buf:
                ts = pc()
                q.append(ts)
                last_data = ts
                if self.status != "running":
                    self.status = "running"
                    self.status_detail = ""
            elif self.status != "silent" and pc() - last_data > SILENT_AFTER_NS:
                self.status_detail = SILENT_HINT
                self.status = "silent"
        dev.close()

    def _reconnect(self):
        """Look for the same controller until it is back or we are told to stop."""
        from .devices import DeviceOpenError, find_again, find_gamepads, open_device

        self.status_detail = GONE_HINT
        self.status = "disconnected"
        while not self._halt.is_set():
            info = find_again(self.info, find_gamepads())
            if info is not None:
                try:
                    dev = open_device(info)
                except DeviceOpenError:
                    pass  # often not ready yet right after plugging in
                else:
                    self.queue.append(None)
                    self.status_detail = ""
                    self.status = "running"
                    return dev
            self._halt.wait(RECONNECT_EVERY_S)
        return None
