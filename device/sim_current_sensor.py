"""
Simulated current sensor for Wokwi (reads a potentiometer on ADC1 GPIO34).

Maps the full 0-3.3 V potentiometer range linearly to 0.0 - max_amps (default 10.0 A).
"""

from machine import ADC, Pin

from core.interfaces import ICurrentSensor


class SimCurrentSensor(ICurrentSensor):
    """Reads an analog voltage on GPIO34 and maps it linearly to simulated amps."""

    def __init__(self, pin: int, max_amps: float = 10.0) -> None:
        self._max_amps = float(max_amps)
        self._adc = ADC(Pin(pin))
        # Configure 11 dB attenuation so the ESP32 ADC reads the full ~0-3.3 V range
        if hasattr(self._adc, "atten"):
            self._adc.atten(ADC.ATTN_11DB)
        self._has_u16 = hasattr(self._adc, "read_u16")
        self._valid = True

    def read_amps(self) -> float:
        """Read potentiometer position and scale to 0.0 .. max_amps."""
        if self._has_u16:
            # read_u16() returns 0..65535 across MicroPython versions and Wokwi
            ratio = self._adc.read_u16() / 65535.0
        else:
            # Fallback for older 12-bit MicroPython builds (0..4095)
            ratio = self._adc.read() / 4095.0

        # Clamp ratio to [0.0, 1.0] in case of minor ADC noise at the rails
        if ratio < 0.0:
            ratio = 0.0
        elif ratio > 1.0:
            ratio = 1.0
        return round(ratio * self._max_amps, 2)

    def is_valid(self) -> bool:
        """Simulated potentiometer is always ready to read."""
        return self._valid
