"""The controller's own report counter (DualSense and DualSense Edge over USB).

Each USB report of these controllers carries a counter that goes up by one and
wraps from 255 to 0, plus a 32-bit clock (both documented by the Linux driver
hid-playstation.c). The counter shows whether reports went missing on the way:

- up by 1          normal
- up by 0          the same report again; not a loss
- up by 2 to 128   that many minus one are missing
- anything else    a jump: a restart, or more missing than can be counted

"Missing" means lost somewhere before PollBench: controller, cable, hub, port,
or the Windows buffer when PollBench was not woken in time. The counter can't
say which. It also can't show reports the controller never made.

Nothing is counted until the counter has behaved well for the first 500
reports. After a reconnect it is checked again.
"""

from __future__ import annotations

VALIDATE_N = 500
REVALIDATE_N = 200
SEQ_OK_RATIO = 0.95
U32 = 1 << 32


class DeviceTrack:
    def __init__(self) -> None:
        self.state = "off"          # off | validating | active | disabled
        self.checked = 0            # reports the counter was used for
        self.missed = 0             # reports known to be lost
        self.duplicates = 0
        self.jumps = 0              # lost or restarted, amount unknown
        self.device_irregular = 0   # counter fine, but the controller's clock jumped
        self._prev_seq: int | None = None
        self._prev_ts: int | None = None
        self._val_buf: list[tuple[int, int]] = []
        self._val_target = VALIDATE_N
        self._tick_units = 0.0      # usual clock step; 0 if the clock isn't usable

    @property
    def reported_state(self) -> str:
        """Being checked again after a reconnect doesn't undo earlier results."""
        if self.state in ("validating", "disabled") and self.checked:
            return "active"
        return self.state

    def break_chain(self) -> None:
        """Reports were skipped on purpose (pause) or stopped for long."""
        self._prev_seq = None
        self._prev_ts = None

    def reset_continuity(self) -> None:
        """After a reconnect: check the counter again before trusting it."""
        self.break_chain()
        if self.state in ("active", "validating"):
            self.state = "validating"
            self._val_buf.clear()
            self._val_target = REVALIDATE_N

    def add(self, seq: int, dev_ts: int) -> None:
        if self.state == "off":
            self.state = "validating"
        prev_seq, prev_ts = self._prev_seq, self._prev_ts
        self._prev_seq, self._prev_ts = seq, dev_ts
        if prev_seq is None:
            return
        dseq = (seq - prev_seq) & 0xFF
        dts = (dev_ts - prev_ts) & (U32 - 1)

        if self.state == "validating":
            self._val_buf.append((dseq, dts))
            if len(self._val_buf) >= self._val_target:
                self._finish_validation()
            return
        if self.state != "active":
            return

        self.checked += 1
        if dseq == 1:
            if self._tick_units and dts > 4 * self._tick_units:
                self.device_irregular += 1
        elif dseq == 0:
            self.duplicates += 1
        elif dseq <= 128:
            self.missed += dseq - 1
        else:
            self.jumps += 1

    def _finish_validation(self) -> None:
        buf = self._val_buf
        ones = sorted(dts for dseq, dts in buf if dseq == 1)
        if len(ones) / len(buf) < SEQ_OK_RATIO:
            self.state = "disabled"
            return
        # The clock is a bonus. At high rates it can tick slower than reports
        # arrive; then only the counter is used.
        p5 = ones[int(0.05 * (len(ones) - 1))]
        p95 = ones[int(0.95 * (len(ones) - 1))]
        self._tick_units = float(ones[len(ones) // 2]) if p5 > 0 and p95 / p5 <= 3.0 else 0.0
        self.state = "active"

    def summary_line(self) -> str:
        state = self.reported_state
        if state == "off":
            return "this one has none"
        if state == "validating":
            return "checking it first"
        if state == "disabled":
            return "not usable"
        line = f"{self.missed:,} missing of {self.checked + self.missed:,}"
        if self.jumps:
            line += f", {self.jumps:,} jump" + ("s" if self.jumps > 1 else "")
        return line
