"""
Test doubles (FakeClock with 30-bit MicroPython wraparound, FakeSensor, FakeNotifier).
"""

from core.interfaces import IClock, ICurrentSensor, INotifier

# MicroPython 32-bit ESP32 ticks_ms() uses 30-bit unsigned integers (0 .. 2^30 - 1)
TICKS_PERIOD = 1 << 30
TICKS_MAX = TICKS_PERIOD - 1
TICKS_HALF = TICKS_PERIOD // 2


class FakeClock(IClock):
    """Controllable clock simulating MicroPython 30-bit ticks_ms() and ticks_diff()."""

    def __init__(self, start_ms: int = 0) -> None:
        self._now = start_ms & TICKS_MAX

    def advance_ms(self, delta_ms: int) -> int:
        """Advance simulated time forward by delta_ms (wrapping at 30 bits)."""
        self._now = (self._now + delta_ms) & TICKS_MAX
        return self._now

    def advance_s(self, delta_s: int) -> int:
        """Advance simulated time forward by delta_s seconds."""
        return self.advance_ms(delta_s * 1000)

    def now_ms(self) -> int:
        return self._now

    def diff_ms(self, new_ms: int, old_ms: int) -> int:
        """Exact MicroPython 30-bit signed ticks_diff(new_ms, old_ms) math."""
        return ((new_ms - old_ms + TICKS_HALF) & TICKS_MAX) - TICKS_HALF


class FakeSensor(ICurrentSensor):
    """Controllable current sensor returning scripted amp values."""

    def __init__(self, amps: float = 0.0, valid: bool = True) -> None:
        self.amps = float(amps)
        self.valid = valid

    def read_amps(self) -> float:
        return self.amps

    def is_valid(self) -> bool:
        return self.valid


class FakeNotifier(INotifier):
    """Records all emitted alert messages for assertions."""

    def __init__(self, signal: str = "18") -> None:
        self.messages = []
        self._signal = signal

    def send_alert(self, message: str) -> bool:
        self.messages.append(message)
        return True

    def tick(self) -> None:
        return None

    def is_busy(self) -> bool:
        return False

    def signal_strength(self) -> str:
        return self._signal
