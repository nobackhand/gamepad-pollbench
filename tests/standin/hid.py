"""A stand-in for the `hid` module: made-up controllers, no hardware needed.

Put this folder on PYTHONPATH and PollBench finds these controllers instead of
real ones. It also works outside Windows (see sitecustomize.py), which is how
the tests and the pictures in the README are made.

POLLBENCH_STANDIN describes the controllers:

    dualsense@1000                 a DualSense at 1,000 Hz (it has a counter)
    generic@250+dualsense@8000     '+' connects two controllers

and after a ':' what happens to it, separated by commas, with times in seconds after opening:

    jitter=20       arrival varies by about 20 µs
    lose=2          two reports vanish every second
    unplug=3-5      gone from second 3 to 5
    sleep=3-5       silent from second 3 to 5
    still           sends nothing at all
    busy            another program holds it: it can't be opened
    bluetooth       connected without a cable
"""

from __future__ import annotations

import os
import random
import time

PADS = {
    "dualsense": (0x054C, 0x0CE6, "Sony Interactive Entertainment", "DualSense"),
    "generic": (0x1234, 0x5678, "Example", "Gamepad [test]"),
}
BUFFER = 64  # reports Windows keeps for a program that is late

_clock = time.perf_counter_ns


def _parse() -> list[dict]:
    pads = []
    spec = os.environ.get("POLLBENCH_STANDIN", "dualsense@1000")
    for i, part in enumerate(p for p in spec.split("+") if p):
        head, _, tail = part.partition(":")
        model, _, rate = head.partition("@")
        pad = {"index": i, "model": model, "rate": int(rate or 1000)}
        for option in filter(None, tail.split(",")):
            key, _, value = option.partition("=")
            pad[key] = tuple(map(float, value.split("-"))) if "-" in value else (
                float(value) if value else True)
        pads.append(pad)
    return pads


_pads = _parse()
_opened: dict[int, int] = {}


def _within(pad: dict, key: str) -> bool:
    if key not in pad or pad["index"] not in _opened:
        return False
    start, end = pad[key]
    return start <= (_clock() - _opened[pad["index"]]) / 1e9 < end


def enumerate(vendor_id: int = 0, product_id: int = 0) -> list[dict]:
    found = []
    for pad in _pads:
        if _within(pad, "unplug"):
            continue
        vid, pid, maker, product = PADS[pad["model"]]
        found.append({
            "path": f"standin-{pad['index']}".encode(),
            "vendor_id": vid, "product_id": pid,
            "manufacturer_string": maker, "product_string": product,
            "serial_number": "", "usage_page": 1, "usage": 5,
            "bus_type": 2 if "bluetooth" in pad else 1,
        })
    return found


class device:
    def open_path(self, path: bytes) -> None:
        self._pad = _pads[int(path.decode().rsplit("-", 1)[1])]
        if "busy" in self._pad or _within(self._pad, "unplug"):
            raise OSError("open failed")
        _opened.setdefault(self._pad["index"], _clock())
        self._interval = 1e9 / self._pad["rate"]
        self._jitter = self._pad.get("jitter", 0) * 1000
        self._rng = random.Random(7)
        self._count = 0
        self._start = _clock()

    def _report(self) -> list[int]:
        n = self._count
        report = [0] * 64
        report[0] = 1
        report[7] = n & 0xFF
        report[28:32] = (int(n * 1000) & 0xFFFFFFFF).to_bytes(4, "little")
        return report

    def read(self, max_length: int, timeout_ms: int = 0) -> list[int]:
        if _within(self._pad, "unplug"):
            raise OSError("read error")
        if "still" in self._pad or _within(self._pad, "sleep"):
            time.sleep(min(timeout_ms, 100) / 1000)
            self._start = _clock() - int(self._count * self._interval)
            return []
        lose = self._pad.get("lose")
        if lose and self._count and self._count % int(self._pad["rate"] / lose) == 0:
            self._count += 1  # this one never arrives; the next one takes twice as long
        due = self._start + (self._count + 1) * self._interval
        if self._jitter:
            due += self._rng.gauss(0, self._jitter)
        late = (_clock() - due) / self._interval
        if late > BUFFER:  # the oldest waiting reports are dropped
            self._count += int(late) - BUFFER
        wait = due - _clock()
        if wait > 200_000:
            time.sleep((wait - 150_000) / 1e9)
        while _clock() < due:
            time.sleep(0)
        self._count += 1
        return self._report()[:max_length]

    def close(self) -> None:
        pass
