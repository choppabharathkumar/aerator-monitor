"""
Non-blocking debounced push-button handler for arm/disarm toggling (GPIO27).
"""

from machine import Pin

from core.interfaces import IClock


class ButtonHandler:
    """Detects clean short button presses without blocking the cooperative loop."""

    def __init__(self, pin: int, clock: IClock, debounce_ms: int = 50) -> None:
        self._pin = Pin(pin, Pin.IN, Pin.PULL_UP)
        self._clock = clock
        self._debounce_ms = debounce_ms

        # Active-low button: 0 means pressed, 1 means released
        initial = self._pin.value()
        self._stable_state = initial
        self._last_raw = initial
        self._last_change_ms = self._clock.now_ms()

    def poll(self) -> bool:
        """
        Poll the button state and return True once per debounced press event.
        """
        now = self._clock.now_ms()
        raw = self._pin.value()

        if raw != self._last_raw:
            self._last_raw = raw
            self._last_change_ms = now
            return False

        if raw != self._stable_state:
            if self._clock.diff_ms(now, self._last_change_ms) >= self._debounce_ms:
                self._stable_state = raw
                # Trigger on transition to pressed (LOW)
                if self._stable_state == 0:
                    return True
        return False
