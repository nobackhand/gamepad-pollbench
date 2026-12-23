"""Single key presses without Enter, for the live screen."""

from __future__ import annotations

import sys


class Keys:
    """Use as a context manager; poll() returns the keys pressed since last time."""

    def __enter__(self) -> "Keys":
        self._msvcrt = None
        self._saved = None
        try:
            import msvcrt
            self._msvcrt = msvcrt
            return self
        except ImportError:
            pass
        # Only the selftest gets here: everything else needs Windows.
        try:
            import termios
            import tty
            if sys.stdin.isatty():
                self._saved = termios.tcgetattr(sys.stdin)
                tty.setcbreak(sys.stdin.fileno())
        except (ImportError, OSError, ValueError):
            self._saved = None
        return self

    def __exit__(self, *exc) -> None:
        if self._saved is not None:
            import termios
            termios.tcsetattr(sys.stdin, termios.TCSADRAIN, self._saved)

    def poll(self) -> list[str]:
        keys: list[str] = []
        if self._msvcrt is not None:
            while self._msvcrt.kbhit():
                ch = self._msvcrt.getwch()
                if ch in ("\x00", "\xe0"):  # arrow and function keys send two codes
                    self._msvcrt.getwch()
                    continue
                keys.append(ch.lower())
        elif self._saved is not None:
            import os
            import select
            while select.select([sys.stdin], [], [], 0)[0]:
                data = os.read(sys.stdin.fileno(), 32)
                if not data:
                    break
                keys += list(data.decode(errors="ignore").lower())
        return keys
