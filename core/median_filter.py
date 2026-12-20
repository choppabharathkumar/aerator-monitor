"""
Fixed-size median filter for smoothing noisy current readings.

Pure Python with no external imports so it runs on ESP32 MicroPython and PC pytest.
"""


class MedianFilter:
    """Computes the running median over the most recent `window_size` samples."""

    def __init__(self, window_size: int = 5) -> None:
        if window_size < 1:
            raise ValueError("window_size must be >= 1")
        self._window_size = int(window_size)
        self._samples = []
        self._last_median = 0.0

    def seed(self, value: float) -> float:
        """Fill the entire window with `value` (used for fast start in BOOT)."""
        val = float(value)
        self._samples = [val] * self._window_size
        self._last_median = val
        return self._last_median

    def push(self, value: float) -> float:
        """Add a sample and return the current median."""
        val = float(value)
        self._samples.append(val)
        if len(self._samples) > self._window_size:
            self._samples.pop(0)

        ordered = sorted(self._samples)
        n = len(ordered)
        mid = n // 2
        if n % 2 == 1:
            self._last_median = ordered[mid]
        else:
            self._last_median = (ordered[mid - 1] + ordered[mid]) / 2.0
        return self._last_median

    def value(self) -> float:
        """Return the latest computed median (0.0 if no samples yet)."""
        return self._last_median

    def count(self) -> int:
        """Return how many samples are currently stored in the window."""
        return len(self._samples)

    def reset(self) -> None:
        """Clear all stored samples."""
        self._samples = []
        self._last_median = 0.0
