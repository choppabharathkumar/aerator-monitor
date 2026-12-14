"""
Serial/REPL mock notifier for Phase 1 & Phase 2 testing (prints SMS payloads).
"""

from core.interfaces import INotifier


class SerialNotifier(INotifier):
    """Prints alert messages to the MicroPython Serial console instead of sending SMS."""

    def __init__(self, numbers=None) -> None:
        self._numbers = list(numbers) if numbers else []
        self._sent_count = 0

    def send_alert(self, message: str) -> bool:
        """Print the outgoing SMS text and target list to Serial."""
        self._sent_count += 1
        targets = ", ".join(self._numbers) if self._numbers else "NO_NUMBERS"
        print("[SMS -> {}] ({} chars) {}".format(targets, len(message), message))
        return True

    def tick(self) -> None:
        """No background work needed for Serial output."""
        return None

    def is_busy(self) -> bool:
        """Serial prints immediately and never stays busy."""
        return False

    def signal_strength(self) -> str:
        """Mock notifier has no cellular modem signal."""
        return "N/A"
