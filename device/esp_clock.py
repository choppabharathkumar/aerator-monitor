"""
ESP32 MicroPython clock implementation using time.ticks_ms() and time.ticks_diff().
"""

import time

from core.interfaces import IClock


class EspClock(IClock):
    """Wraps MicroPython monotonic millisecond ticks safely across 30-bit wraparound."""

    def now_ms(self) -> int:
        """Return current MicroPython millisecond tick counter."""
        return time.ticks_ms()

    def diff_ms(self, new_ms: int, old_ms: int) -> int:
        """
        Return signed elapsed ms (new_ms - old_ms) using time.ticks_diff().

        Valid only for intervals shorter than ~6 days on 32-bit ESP32 MicroPython.
        """
        return time.ticks_diff(new_ms, old_ms)
