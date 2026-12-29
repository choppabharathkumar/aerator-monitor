"""
Pure-Python AC RMS, CT-clamp conversion, validation, and clipping math helpers.

No `machine` or external library imports so the math can be unit-tested on PC.
"""

import math

SUPPORTED_CT_TYPES = ("current_output", "voltage_output")


def compute_ac_rms_mv(samples_uv, count: int):
    """
    Remove DC offset and compute AC RMS voltage in millivolts from microvolt samples.

    Returns `(dc_offset_mv, v_rms_mv)`.
    """
    if count <= 0:
        return 0.0, 0.0

    total_uv = 0
    for i in range(count):
        total_uv += samples_uv[i]
    mean_uv = total_uv / float(count)

    sum_sq_mv = 0.0
    for i in range(count):
        ac_mv = (samples_uv[i] - mean_uv) * 0.001
        sum_sq_mv += ac_mv * ac_mv

    v_rms_mv = math.sqrt(sum_sq_mv / float(count))
    return mean_uv * 0.001, v_rms_mv


def validate_ct_config(
    ct_type: str = "current_output",
    ct_ratio: float = 2000.0,
    burden_ohms: float = 33.0,
    ct_fullscale_amps: float = 30.0,
    ct_fullscale_volts: float = 1.0,
    cal_factor: float = 1.0,
    max_amps: float = 0.0,
    vref_mv: float = 3300.0,
    clip_tol_pct: float = 2.0,
):
    """
    Validate CT configuration parameters at boot.

    Raises `ValueError` for unknown `ct_type` or invalid positive scales.
    Returns a warning string if `max_amps > 0` could clip the 0..3.3 V ADC input, else None.
    """
    if ct_type not in SUPPORTED_CT_TYPES:
        raise ValueError(
            "Unknown CT_TYPE '{}'. Expected one of: {}".format(
                ct_type, ", ".join(SUPPORTED_CT_TYPES)
            )
        )
    if float(cal_factor) <= 0.0:
        raise ValueError("CAL_FACTOR must be > 0")

    if ct_type == "voltage_output":
        if float(ct_fullscale_amps) <= 0.0 or float(ct_fullscale_volts) <= 0.0:
            raise ValueError("CT_FULLSCALE_AMPS and CT_FULLSCALE_VOLTS must be > 0")
        volts_per_amp = float(ct_fullscale_volts) / (float(ct_fullscale_amps) * float(cal_factor))
    else:
        if float(ct_ratio) <= 0.0 or float(burden_ohms) <= 0.0:
            raise ValueError("CT_RATIO and BURDEN_OHMS must be > 0")
        volts_per_amp = float(burden_ohms) / (float(ct_ratio) * float(cal_factor))

    if float(max_amps) > 0.0:
        v_rms_mv = float(max_amps) * volts_per_amp * 1000.0
        v_peak_mv = v_rms_mv * math.sqrt(2.0)
        headroom_mv = (float(vref_mv) * 0.5) * (1.0 - (float(clip_tol_pct) / 100.0))
        if v_peak_mv >= headroom_mv:
            return (
                "[WARN] CT scale may clip at MAX_AMPS={:.1f}A "
                "(peak {:.0f} mV >= {:.0f} mV ADC half-scale headroom).".format(
                    float(max_amps), v_peak_mv, headroom_mv
                )
            )
    return None


def mv_rms_to_amps(
    v_rms_mv: float,
    ct_ratio: float = 2000.0,
    burden_ohms: float = 33.0,
    cal_factor: float = 1.0,
    ct_type: str = "current_output",
    ct_fullscale_amps: float = 30.0,
    ct_fullscale_volts: float = 1.0,
) -> float:
    """
    Convert RMS voltage (mV) to primary AC current (Amps).

    - "current_output": Irms = (Vrms_volts / BURDEN_OHMS) * CT_RATIO * CAL_FACTOR
    - "voltage_output": Irms = (Vrms_volts / CT_FULLSCALE_VOLTS) * CT_FULLSCALE_AMPS * CAL_FACTOR
    """
    if ct_type not in SUPPORTED_CT_TYPES:
        raise ValueError("Unknown CT_TYPE '{}'".format(ct_type))

    v_rms_volts = v_rms_mv * 0.001
    if ct_type == "voltage_output":
        if ct_fullscale_volts <= 0.0:
            raise ValueError("ct_fullscale_volts must be > 0")
        return (v_rms_volts / float(ct_fullscale_volts)) * float(ct_fullscale_amps) * float(cal_factor)

    if burden_ohms <= 0.0:
        raise ValueError("burden_ohms must be > 0")
    return (v_rms_volts / float(burden_ohms)) * float(ct_ratio) * float(cal_factor)


def analyze_clipping(
    samples_uv,
    count: int,
    rail_high_uv: int = 3300000,
    tol_pct: float = 2.0,
    share_pct: float = 2.0,
):
    """
    Detect ADC rail clipping ("saturated") when >= `share_pct`% of samples
    fall within `tol_pct`% of 0 V or `rail_high_uv` (3.3 V).

    Returns `(is_saturated, clipped_count, clipped_pct)`.
    """
    if count <= 0:
        return False, 0, 0.0

    tol_ratio = float(tol_pct) / 100.0
    low_lim = float(rail_high_uv) * tol_ratio
    high_lim = float(rail_high_uv) * (1.0 - tol_ratio)

    clipped = 0
    for i in range(count):
        v = samples_uv[i]
        if v <= low_lim or v >= high_lim:
            clipped += 1

    pct = (clipped * 100.0) / float(count)
    return (pct >= float(share_pct)), clipped, pct


def compute_min_window_samples(
    cycles: int = 5,
    min_per_cycle: float = 20.0,
    measured_sps: float = None,
    window_us: int = None,
) -> int:
    """
    Compute minimum samples required for one ADC measurement window:
    always >= ceil(cycles * min_per_cycle) (e.g. 100 for 5 cycles @ 20/cyc),
    and at least 50% of expected count from measured sample rate so mid-run stalls
    are caught immediately.
    """
    floor_count = int(math.ceil(float(cycles) * float(min_per_cycle)))
    if measured_sps is not None and window_us is not None and measured_sps > 0.0 and window_us > 0:
        expected = float(measured_sps) * (float(window_us) / 1000000.0)
        dynamic_floor = int(math.floor(expected * 0.5))
        if dynamic_floor > floor_count:
            return dynamic_floor
    return floor_count
