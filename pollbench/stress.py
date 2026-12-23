"""CPU load on demand: does the rate hold while the PC is busy?"""

from __future__ import annotations

import multiprocessing
import os
import signal

# "spawn" is what Windows always does; asking for it keeps other systems the same.
_mp = multiprocessing.get_context("spawn")


def _burn() -> None:
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # Ctrl+C is the parent's business
    parent = multiprocessing.parent_process()
    x = 1.0000001
    while parent is None or parent.is_alive():  # never keep burning on our own
        for _ in range(2_000_000):
            x = x * 1.0000001 % 1e9 + 1.0


class Stress:
    def __init__(self) -> None:
        self._procs: list = []
        self.workers = max(1, (os.cpu_count() or 4) // 2)

    @property
    def on(self) -> bool:
        return bool(self._procs)

    def toggle(self) -> bool:
        if self._procs:
            self.stop()
        else:
            for _ in range(self.workers):
                p = _mp.Process(target=_burn, daemon=True)
                p.start()
                self._procs.append(p)
        return self.on

    def stop(self) -> None:
        for p in self._procs:
            p.terminate()
        for p in self._procs:
            p.join(timeout=2)
        self._procs.clear()
