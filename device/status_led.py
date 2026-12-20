"""
Non-blocking status LED controller on GPIO2.
"""

from machine import Pin

from core.interfaces import IClock


class StatusLed:
    """Drives blink patterns on the onboard LED without calling time.sleep()."""

    # (on_ms, off_ms): if off_ms == 0, LED stays solid ON; if on_ms == 0, solid OFF
    _PATTERNS = {
        "BOOT": (200, 200),
        "ARMED": (1800, 200),       # Mostly ON with a brief blink every 2 s (heartbeat)
        "RUNNING": (1800, 200),
        "DISARMED": (1000, 1000),   # Slow 1 Hz blink (maintenance mode)
        "STOP_PENDING": (400, 400),
        "ALERT": (250, 250),        # Fast blink when alerted
        "STOPPED_ALERTED": (250, 250),
        "RECOVERY_PENDING": (150, 850),
        "LEARNING": (100, 100),     # Rapid learn-in-progress blink
    }

    def __init__(self, pin: int, clock: IClock) -> None:
        self._pin = Pin(pin, Pin.OUT)
        self._clock = clock
        self._mode = "BOOT"
        self._is_on = False
        self._last_toggle_ms = self._clock.now_ms()
        self._set_pin(False)

    def _set_pin(self, on: bool) -> None:
        self._is_on = on
        self._pin.value(1 if on else 0)

    def set_mode(self, mode: str) -> None:
        """Switch LED blink pattern when the monitor state changes."""
        if mode != self._mode:
            self._mode = mode
            self._last_toggle_ms = self._clock.now_ms()
            on_ms, off_ms = self._PATTERNS.get(mode, (500, 500))
            if off_ms == 0:
                self._set_pin(True)
            elif on_ms == 0:
                self._set_pin(False)
            else:
                self._set_pin(True)

    def update(self) -> None:
        """Advance the LED blink pattern; call frequently from main loop."""
        on_ms, off_ms = self._PATTERNS.get(self._mode, (500, 500))
        if off_ms == 0 or on_ms == 0:
            return

        now = self._clock.now_ms()
        target_ms = on_ms if self._is_on else off_ms
        if self._clock.diff_ms(now, self._last_toggle_ms) >= target_ms:
            self._last_toggle_ms = now
            self._set_pin(not self._is_on)
