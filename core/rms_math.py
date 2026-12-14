"""
Pure-Python AC RMS and CT-clamp current math helpers.

No `machine` or external library imports so the math can be unit-tested on PC.
"""

import math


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


def mv_rms_to_amps(
    v_rms_mv: float,
    ct_ratio: float,
    burden_ohms: float,
    cal_factor: float,
) -> float:
    """
    Convert RMS burden voltage (mV) to primary AC current (Amps).

    Formula: Irms = (Vrms_volts / BURDEN_OHMS) * CT_RATIO * CAL_FACTOR
    """
    if burden_ohms <= 0.0:
        raise ValueError("burden_ohms must be > 0")
    v_rms_volts = v_rms_mv * 0.001
    return (v_rms_volts / float(burden_ohms)) * float(ct_ratio) * float(cal_factor)
