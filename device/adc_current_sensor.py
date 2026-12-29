"""
Real AC current sensor driver for SCT-013 CT clamp on ESP32 ADC1 (GPIO34).

Samples across 5 whole 50 Hz mains cycles (100 ms), removes the ~1.65 V DC bias,
computes true RMS voltage, and converts to Amps using CT_RATIO, BURDEN_OHMS,
and CAL_FACTOR from config.py.

Automatically checks MicroPython ADC.read_uv() availability, measures real
samples/sec, and switches to a @micropython.native capture loop if rate falls
below ~20 samples per 50 Hz cycle (1,000 samples/sec).
"""

import array
import sys
import time
from machine import ADC, Pin

from core.interfaces import ICurrentSensor
from core.rms_math import (
    analyze_clipping,
    compute_ac_rms_mv,
    compute_min_window_samples,
    mv_rms_to_amps,
    validate_ct_config,
)

try:
    import micropython
    _native = micropython.native
except Exception:
    def _native(fn):
        return fn


@_native
def _capture_native_uv(read_fn, buf, max_len: int, window_us: int) -> int:
    """Native-compiled tight burst capture using microvolt reads."""
    ticks_us = time.ticks_us
    ticks_diff = time.ticks_diff
    start = ticks_us()
    idx = 0
    while idx < max_len and ticks_diff(ticks_us(), start) < window_us:
        buf[idx] = read_fn()
        idx += 1
    return idx


@_native
def _capture_native_u16(read_u16_fn, buf, max_len: int, window_us: int) -> int:
    """Native-compiled fallback burst capture converting 16-bit counts to uV."""
    ticks_us = time.ticks_us
    ticks_diff = time.ticks_diff
    start = ticks_us()
    idx = 0
    while idx < max_len and ticks_diff(ticks_us(), start) < window_us:
        # 3,300,000 uV / 65535 ~= 50.35477 uV per count
        buf[idx] = (read_u16_fn() * 3300000) // 65535
        idx += 1
    return idx


class AdcCurrentSensor(ICurrentSensor):
    """Oversampled 50 Hz RMS current measurement using ESP32 ADC1."""

    MIN_SAMPLES_PER_CYCLE = 20.0
    BUFFER_SIZE = 3000  # 12 KB pre-allocated; handles up to ~30 kHz over 100 ms

    def __init__(
        self,
        pin: int,
        ct_ratio: float = 2000.0,
        burden_ohms: float = 33.0,
        cal_factor: float = 1.0,
        mains_freq_hz: int = 50,
        cycles: int = 5,
        calibration_mode: bool = False,
        shared_buf=None,
        channel_name: str = "",
        ct_type: str = "current_output",
        ct_fullscale_amps: float = 30.0,
        ct_fullscale_volts: float = 1.0,
        max_amps: float = 0.0,
        clip_tol_pct: float = 2.0,
        clip_share_pct: float = 2.0,
        min_samples_per_cycle: float = 20.0,
    ) -> None:
        self._ct_type = str(ct_type)
        self._ct_ratio = float(ct_ratio)
        self._burden_ohms = float(burden_ohms)
        self._ct_fullscale_amps = float(ct_fullscale_amps)
        self._ct_fullscale_volts = float(ct_fullscale_volts)
        self._cal_factor = float(cal_factor)
        self._mains_freq_hz = int(mains_freq_hz)
        self._cycles = int(cycles)
        self._calibration_mode = bool(calibration_mode)
        self._channel_name = channel_name
        self._clip_tol_pct = float(clip_tol_pct)
        self._clip_share_pct = float(clip_share_pct)
        self._min_samples_per_cycle = float(min_samples_per_cycle)

        clip_warn = validate_ct_config(
            ct_type=self._ct_type,
            ct_ratio=self._ct_ratio,
            burden_ohms=self._burden_ohms,
            ct_fullscale_amps=self._ct_fullscale_amps,
            ct_fullscale_volts=self._ct_fullscale_volts,
            cal_factor=self._cal_factor,
            max_amps=max_amps,
            clip_tol_pct=self._clip_tol_pct,
        )
        if clip_warn:
            print(clip_warn)

        self._window_us = int((1000000.0 / self._mains_freq_hz) * self._cycles)
        self._adc = ADC(Pin(pin))
        if hasattr(self._adc, "atten"):
            self._adc.atten(ADC.ATTN_11DB)

        self._has_read_uv = hasattr(self._adc, "read_uv")
        self._has_read_u16 = hasattr(self._adc, "read_u16")
        self._buf = shared_buf if shared_buf is not None else array.array("i", [0] * self.BUFFER_SIZE)
        self._max_len = len(self._buf)

        self._use_native = False
        self._baseline_sps = None
        self._last_samples = 0
        self._last_sps = 0.0
        self._last_samples_per_cycle = 0.0
        self._last_dc_mv = 0.0
        self._last_vrms_mv = 0.0
        self._last_irms = 0.0
        self._last_valid = False
        self._last_fault_reason = ""
        self._checked_speed = False

        self._report_capabilities()

    def fault_reason(self) -> str:
        """Return short description of last sample validity problem, if any."""
        return self._last_fault_reason

    def _report_capabilities(self) -> None:
        ver = getattr(sys.implementation, "version", ("?", "?", "?"))
        ver_str = "{}.{}.{}".format(ver[0], ver[1], ver[2])
        print(
            "[ADC] MicroPython v{} | read_uv()={} | window={} us ({} cycles @ {} Hz)".format(
                ver_str,
                self._has_read_uv,
                self._window_us,
                self._cycles,
                self._mains_freq_hz,
            )
        )
        if not self._has_read_uv:
            print("[ADC] WARN: ADC.read_uv() unavailable in this MicroPython build; using scaled read_u16/read.")

    def _read_single_uv(self) -> int:
        if self._has_read_uv:
            return self._adc.read_uv()
        if self._has_read_u16:
            return (self._adc.read_u16() * 3300000) // 65535
        return (self._adc.read() * 3300000) // 4095

    def _capture_standard(self) -> int:
        ticks_us = time.ticks_us
        ticks_diff = time.ticks_diff
        start = ticks_us()
        idx = 0
        max_len = self._max_len
        window_us = self._window_us
        buf = self._buf

        if self._has_read_uv:
            read_fn = self._adc.read_uv
            while idx < max_len and ticks_diff(ticks_us(), start) < window_us:
                buf[idx] = read_fn()
                idx += 1
        elif self._has_read_u16:
            read_u16 = self._adc.read_u16
            while idx < max_len and ticks_diff(ticks_us(), start) < window_us:
                buf[idx] = (read_u16() * 3300000) // 65535
                idx += 1
        else:
            read_raw = self._adc.read
            while idx < max_len and ticks_diff(ticks_us(), start) < window_us:
                buf[idx] = (read_raw() * 3300000) // 4095
                idx += 1
        return idx

    def _capture_fast(self) -> int:
        if self._has_read_uv:
            return _capture_native_uv(
                self._adc.read_uv,
                self._buf,
                self._max_len,
                self._window_us,
            )
        if self._has_read_u16:
            return _capture_native_u16(
                self._adc.read_u16,
                self._buf,
                self._max_len,
                self._window_us,
            )
        return self._capture_standard()

    def last_diagnostics(self):
        """Return tuple `(samples, sps, samples_per_cycle, dc_mv, vrms_mv, irms, method)`."""
        method = "native" if self._use_native else "standard"
        return (
            self._last_samples,
            self._last_sps,
            self._last_samples_per_cycle,
            self._last_dc_mv,
            self._last_vrms_mv,
            self._last_irms,
            method,
        )

    def read_amps(self) -> float:
        """Capture 5 whole 50 Hz cycles, remove DC offset, and return Irms."""
        t0 = time.ticks_us()
        if self._use_native:
            count = self._capture_fast()
        else:
            count = self._capture_standard()
        elapsed_us = time.ticks_diff(time.ticks_us(), t0)

        if elapsed_us <= 0:
            elapsed_us = self._window_us

        sps = (count * 1000000.0) / float(elapsed_us)
        per_cycle = count / float(self._cycles)

        # Amendment 4: on first measurement, switch to @micropython.native if < 20 samples/cycle
        if not self._checked_speed:
            self._checked_speed = True
            print(
                "[ADC] Measured standard sample rate: {:.0f} samples/s ({:.1f} samples/cycle)".format(
                    sps, per_cycle
                )
            )
            if per_cycle < self.MIN_SAMPLES_PER_CYCLE:
                print(
                    "[ADC] Below {} samples/cycle -> switching to @micropython.native capture!".format(
                        int(self.MIN_SAMPLES_PER_CYCLE)
                    )
                )
                self._use_native = True
                t1 = time.ticks_us()
                count = self._capture_fast()
                elapsed_us = max(1, time.ticks_diff(time.ticks_us(), t1))
                sps = (count * 1000000.0) / float(elapsed_us)
                per_cycle = count / float(self._cycles)
                print(
                    "[ADC] Native sample rate: {:.0f} samples/s ({:.1f} samples/cycle)".format(
                        sps, per_cycle
                    )
                )
            self._baseline_sps = sps

        min_needed = compute_min_window_samples(
            cycles=self._cycles,
            min_per_cycle=self._min_samples_per_cycle,
            measured_sps=self._baseline_sps,
            window_us=self._window_us,
        )
        saturated, _, clip_pct = analyze_clipping(
            self._buf,
            count,
            tol_pct=self._clip_tol_pct,
            share_pct=self._clip_share_pct,
        )

        dc_mv, vrms_mv = compute_ac_rms_mv(self._buf, count)
        irms = mv_rms_to_amps(
            v_rms_mv=vrms_mv,
            ct_ratio=self._ct_ratio,
            burden_ohms=self._burden_ohms,
            cal_factor=self._cal_factor,
            ct_type=self._ct_type,
            ct_fullscale_amps=self._ct_fullscale_amps,
            ct_fullscale_volts=self._ct_fullscale_volts,
        )

        self._last_samples = count
        self._last_sps = sps
        self._last_samples_per_cycle = per_cycle
        self._last_dc_mv = dc_mv
        self._last_vrms_mv = vrms_mv
        self._last_irms = round(irms, 2)

        if count < min_needed:
            self._last_valid = False
            self._last_fault_reason = "too few samples ({} < {})".format(count, min_needed)
        elif saturated:
            self._last_valid = False
            self._last_fault_reason = "sensor saturated ({:.1f}% clipped)".format(clip_pct)
        else:
            self._last_valid = True
            self._last_fault_reason = ""

        if self._calibration_mode:
            method = "native" if self._use_native else "standard"
            if self._channel_name:
                ch_label = "A{}".format(self._channel_name) if str(self._channel_name).isdigit() else str(self._channel_name)
                ch_tag = "ch={} | ".format(ch_label)
            else:
                ch_tag = ""
            print(
                "[CAL] {}method={} | n={} ({:.0f} sps, {:.1f}/cyc) | DC={:.1f} mV | Vrms={:.2f} mV | Irms={:.2f} A".format(
                    ch_tag, method, count, sps, per_cycle, dc_mv, vrms_mv, self._last_irms
                )
            )

        return self._last_irms

    def is_valid(self) -> bool:
        """Valid only if sample count >= dynamic minimum and ADC is not saturated."""
        return self._last_valid
