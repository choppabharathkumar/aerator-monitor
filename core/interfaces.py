"""
Hardware abstraction interfaces for Aerator Monitor.

Pure Python with NO `machine`, `uos`, or `abc` imports so these base classes
run identically on ESP32 MicroPython and on a PC under pytest.
"""


class IClock:
    """Millisecond clock interface with wraparound-safe elapsed time math."""

    def now_ms(self) -> int:
        """Return the current monotonic millisecond tick count."""
        raise NotImplementedError

    def diff_ms(self, new_ms: int, old_ms: int) -> int:
        """
        Return signed milliseconds elapsed from `old_ms` to `new_ms`.

        Valid for intervals shorter than ~6 days on 32-bit MicroPython
        (30-bit ticks_ms wraps every ~12.42 days; signed range is +/- ~6.21 days).
        """
        raise NotImplementedError


class ICurrentSensor:
    """Interface for measuring motor supply current in Amps RMS."""

    def read_amps(self) -> float:
        """Measure and return the latest RMS current in amperes."""
        raise NotImplementedError

    def is_valid(self) -> bool:
        """Return True if the sensor is healthy and producing valid readings."""
        raise NotImplementedError


class INotifier:
    """Non-blocking alert notification interface (Serial, SMS modem, etc.)."""

    def send_alert(self, message: str) -> bool:
        """
        Queue or emit an alert message without blocking the main loop.

        Returns True if accepted/sent, False if the queue is full or failed.
        """
        raise NotImplementedError

    def send_alert_with_meta(
        self,
        message: str,
        kind: str = "",
        channel: str = "",
        call_eligible=None,
    ) -> bool:
        """Optional structured alert entry point; falls back to `send_alert()`."""
        return self.send_alert(message)

    def tick(self) -> None:
        """Advance any non-blocking background send state machine."""
        raise NotImplementedError

    def is_busy(self) -> bool:
        """Return True while a message transfer is actively in progress."""
        raise NotImplementedError

    def signal_strength(self) -> str:
        """Return human-readable signal strength (e.g. '18' or 'N/A')."""
        return "N/A"


OBSERVE_ONLY_ALLOWED_KINDS = ("ALIVE", "BOOT_SMS", "BOOT_ONLINE", "LEARN")


def classify_notification_text(message: str) -> str:
    """Classify plain SMS text when callers use `send_alert()` without explicit `kind`."""
    if message.startswith("DANGER:"):
        return "MAX_AMPS"
    if message.startswith("ALERT: Sensor problem"):
        return "SENSOR_FAULT"
    if message.startswith("ALERT:"):
        return "STOPPED"
    if message.startswith("REMINDER"):
        return "REMINDER"
    if message.startswith("WARNING:"):
        return "HIGH_WARN"
    if message.startswith("OK: Sensor recovered"):
        return "SENSOR_RECOVERED"
    if message.startswith("OK: High current cleared"):
        return "HIGH_WARN_OK"
    if message.startswith("OK: Current") and "below limit" in message:
        return "MAX_AMPS_OK"
    if message.startswith("OK:"):
        return "RECOVERED"
    if message.startswith("Current higher than learned:"):
        return "HIGH_CURRENT"
    if message.startswith("Aerator Monitor online."):
        return "BOOT_SMS"
    if message.startswith("Alive."):
        return "ALIVE"
    if (
        message.startswith("Learned ")
        or message.startswith("Learn would LOWER")
        or message.startswith("New baseline")
    ):
        return "LEARN"
    return "INFO"


class IBaselineStore:
    """Persistent storage interface for learned per-channel baselines."""

    def load(self):
        """Load raw baseline dict from storage (returns None or {} if missing/corrupt)."""
        raise NotImplementedError

    def save(self, data: dict, create_backup: bool = False) -> bool:
        """Persist baseline dict atomically (optionally keeping a .bak copy first)."""
        raise NotImplementedError


class IAlertQueueStore:
    """Persistent flash-backed storage interface for pending critical alerts & calls."""

    def load(self):
        """Load persisted critical queue payload dict (or None if missing/corrupt)."""
        raise NotImplementedError

    def save(self, data: dict, create_backup: bool = True) -> bool:
        """Atomically persist critical queue payload dict (returning False on error)."""
        raise NotImplementedError
