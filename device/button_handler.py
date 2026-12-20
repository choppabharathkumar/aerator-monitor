"""
Non-blocking debounced push-button handler (short press and long hold).
"""

from machine import Pin

from core.interfaces import IClock


class ButtonHandler:
    """Detects clean short presses and continuous long holds without blocking."""

    def __init__(self, pin: int, clock: IClock, debounce_ms: int = 50) -> None:
        self._pin = Pin(pin, Pin.IN, Pin.PULL_UP)
        self._clock = clock
        self._debounce_ms = debounce_ms

        # Active-low button: 0 means pressed, 1 means released
        initial = self._pin.value()
        self._stable_state = initial
        self._last_raw = initial
        self._last_change_ms = self._clock.now_ms()
        self._pressed_since_ms = self._clock.now_ms() if initial == 0 else None
        self._hold_fired = False

    def _update_debounce(self) -> bool:
        """Update debounced state; return True on fresh transition to pressed."""
        now = self._clock.now_ms()
        raw = self._pin.value()

        if raw != self._last_raw:
            self._last_raw = raw
            self._last_change_ms = now
            return False

        if raw != self._stable_state:
            if self._clock.diff_ms(now, self._last_change_ms) >= self._debounce_ms:
                self._stable_state = raw
                if self._stable_state == 0:
                    self._pressed_since_ms = now
                    self._hold_fired = False
                    return True
                self._pressed_since_ms = None
                self._hold_fired = False
        return False

    def poll(self) -> bool:
        """Return True once per debounced short-press transition."""
        return self._update_debounce()

    def poll_hold(self, hold_ms: int) -> bool:
        """Return True once per continuous button hold >= `hold_ms`."""
        self._update_debounce()
        if self._stable_state == 0 and (not self._hold_fired) and (self._pressed_since_ms is not None):
            now = self._clock.now_ms()
            if self._clock.diff_ms(now, self._pressed_since_ms) >= hold_ms:
                self._hold_fired = True
                return True
        return False
