"""
Pure-Python baseline schema validation and serialization helpers.
"""

import math

SCHEMA_VERSION = 1


def validate_loaded_baselines(
    raw_data,
    expected_units_by_channel: dict,
    min_learn_amps: float = 0.5,
    expected_modes_by_channel: dict = None,
) -> dict:
    """
    Validate a parsed baseline dict and return `{channel_name: {...}}`.

    Invalid entries, corrupt structures, or channels whose stored `units` or `mode`
    no longer match `config.py` are skipped with a clear `[WARN]` message.
    """
    if raw_data is None:
        return {}
    if not isinstance(raw_data, dict):
        print("[WARN] Baseline store invalid (root not dict); using config thresholds.")
        return {}
    if raw_data.get("version") != SCHEMA_VERSION:
        print("[WARN] Baseline store version mismatch; using config thresholds.")
        return {}

    channels = raw_data.get("channels")
    if not isinstance(channels, dict):
        print("[WARN] Baseline store missing 'channels' dict; using config thresholds.")
        return {}

    expected_modes = expected_modes_by_channel or {}
    valid = {}
    for ch_name, entry in channels.items():
        if not isinstance(entry, dict):
            print("[WARN] Ignoring corrupt baseline entry for Wire {}.".format(ch_name))
            continue

        b_val = entry.get("baseline_amps")
        u_val = entry.get("units", 1)
        stored_mode = entry.get("mode", "threshold")
        conf_val = entry.get("confirmed_baseline_amps", b_val)

        if not isinstance(b_val, (int, float)) or isinstance(b_val, bool):
            print("[WARN] Ignoring non-numeric baseline for Wire {}.".format(ch_name))
            continue
        if math.isnan(b_val) or math.isinf(b_val) or b_val < min_learn_amps:
            print("[WARN] Ignoring out-of-range baseline ({}) for Wire {}.".format(b_val, ch_name))
            continue
        if not isinstance(conf_val, (int, float)) or isinstance(conf_val, bool) or math.isnan(conf_val) or math.isinf(conf_val) or conf_val < min_learn_amps:
            conf_val = b_val

        if ch_name in expected_modes and str(stored_mode) != str(expected_modes[ch_name]):
            print(
                "[WARN] Wire {} stored mode ({}) != config mode ({}); falling back.".format(
                    ch_name, stored_mode, expected_modes[ch_name]
                )
            )
            continue

        if str(stored_mode) != "level":
            if not isinstance(u_val, int) or isinstance(u_val, bool) or not (1 <= u_val <= 4):
                print("[WARN] Ignoring invalid units ({}) for Wire {}.".format(u_val, ch_name))
                continue
            if ch_name in expected_units_by_channel and int(expected_units_by_channel[ch_name]) != u_val:
                print(
                    "[WARN] Wire {} stored units ({}) != config units ({}); please re-learn! Falling back to config.".format(
                        ch_name, u_val, expected_units_by_channel[ch_name]
                    )
                )
                continue
        else:
            u_val = 1

        valid[str(ch_name)] = {
            "baseline_amps": round(float(b_val), 2),
            "confirmed_baseline_amps": round(float(conf_val), 2),
            "units": int(u_val),
            "mode": str(stored_mode),
        }

    return valid


def build_baseline_payload(baselines_by_channel: dict) -> dict:
    """Build versioned JSON-serializable dict for persistence."""
    out = {}
    for k, v in baselines_by_channel.items():
        b_amps = round(float(v["baseline_amps"]), 2)
        conf_amps = round(float(v.get("confirmed_baseline_amps", b_amps)), 2)
        out[str(k)] = {
            "baseline_amps": b_amps,
            "confirmed_baseline_amps": conf_amps,
            "units": int(v.get("units", 1)),
            "mode": str(v.get("mode", "threshold")),
        }
    return {
        "version": SCHEMA_VERSION,
        "channels": out,
    }
