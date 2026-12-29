"""
Pure-Python baseline and critical alert-queue schema validation & serialization helpers.
"""

import math

SCHEMA_VERSION = 1
ALERT_QUEUE_SCHEMA_VERSION = 1
VALID_CHANNEL_IDS = ("1", "2", "3", "4")
VALID_MODES = ("level", "threshold")


def _is_valid_finite_number(val, min_val: float, max_val: float) -> bool:
    if not isinstance(val, (int, float)) or isinstance(val, bool):
        return False
    if math.isnan(val) or math.isinf(val):
        return False
    return min_val <= float(val) <= max_val


def _validate_baselines_internal(
    raw_data,
    expected_units_by_channel=None,
    min_learn_amps: float = 0.5,
    expected_modes_by_channel=None,
    max_baseline_amps: float = 500.0,
):
    """
    Validate a baseline dict and return `(all_entries_valid: bool, valid_channels: dict)`.
    """
    if raw_data is None:
        return False, {}
    if not isinstance(raw_data, dict):
        print("[WARN] Baseline store invalid (root not dict); using config thresholds.")
        return False, {}

    ver = raw_data.get("version")
    if isinstance(ver, bool) or ver != SCHEMA_VERSION:
        print("[WARN] Baseline store version mismatch; using config thresholds.")
        return False, {}

    channels = raw_data.get("channels")
    if not isinstance(channels, dict):
        print("[WARN] Baseline store missing 'channels' dict; using config thresholds.")
        return False, {}

    expected_units = expected_units_by_channel or {}
    expected_modes = expected_modes_by_channel or {}
    valid = {}
    all_ok = True

    for ch_name, entry in channels.items():
        if not isinstance(ch_name, str) or ch_name not in VALID_CHANNEL_IDS:
            print("[WARN] Ignoring invalid baseline channel ID '{}'.".format(ch_name))
            all_ok = False
            continue
        if not isinstance(entry, dict):
            print("[WARN] Ignoring corrupt baseline entry for Wire {}.".format(ch_name))
            all_ok = False
            continue
        if "baseline_amps" not in entry:
            print("[WARN] Missing required 'baseline_amps' for Wire {}.".format(ch_name))
            all_ok = False
            continue

        b_val = entry.get("baseline_amps")
        if not _is_valid_finite_number(b_val, min_learn_amps, max_baseline_amps):
            print("[WARN] Ignoring invalid/out-of-range baseline ({}) for Wire {}.".format(b_val, ch_name))
            all_ok = False
            continue

        if "confirmed_baseline_amps" in entry:
            conf_val = entry.get("confirmed_baseline_amps")
            if not _is_valid_finite_number(conf_val, min_learn_amps, max_baseline_amps):
                print(
                    "[WARN] Ignoring invalid 'confirmed_baseline_amps' ({}) for Wire {}.".format(
                        conf_val, ch_name
                    )
                )
                all_ok = False
                continue
        else:
            conf_val = b_val

        stored_mode = entry.get("mode", "threshold")
        if not isinstance(stored_mode, str) or stored_mode not in VALID_MODES:
            print("[WARN] Ignoring invalid mode ({}) for Wire {}.".format(stored_mode, ch_name))
            all_ok = False
            continue

        if ch_name in expected_modes and str(stored_mode) != str(expected_modes[ch_name]):
            print(
                "[WARN] Wire {} stored mode ({}) != config mode ({}); falling back.".format(
                    ch_name, stored_mode, expected_modes[ch_name]
                )
            )
            all_ok = False
            continue

        u_val = entry.get("units", 1)
        if str(stored_mode) != "level":
            if not isinstance(u_val, int) or isinstance(u_val, bool) or not (1 <= u_val <= 4):
                print("[WARN] Ignoring invalid units ({}) for Wire {}.".format(u_val, ch_name))
                all_ok = False
                continue
            if ch_name in expected_units and int(expected_units[ch_name]) != u_val:
                print(
                    "[WARN] Wire {} stored units ({}) != config units ({}); please re-learn! Falling back to config.".format(
                        ch_name, u_val, expected_units[ch_name]
                    )
                )
                all_ok = False
                continue
        else:
            if "units" in entry:
                if not isinstance(u_val, int) or isinstance(u_val, bool) or u_val != 1:
                    print("[WARN] Invalid units ({}) for level-mode Wire {}.".format(u_val, ch_name))
                    all_ok = False
                    continue
            u_val = 1

        valid[str(ch_name)] = {
            "baseline_amps": round(float(b_val), 2),
            "confirmed_baseline_amps": round(float(conf_val), 2),
            "units": int(u_val),
            "mode": str(stored_mode),
        }

    return all_ok, valid


def is_valid_baseline_payload(
    raw_data,
    expected_units_by_channel=None,
    min_learn_amps: float = 0.5,
    expected_modes_by_channel=None,
    max_baseline_amps: float = 500.0,
) -> bool:
    """Strict boolean validation: True iff root schema AND all entries validate cleanly."""
    all_ok, _ = _validate_baselines_internal(
        raw_data,
        expected_units_by_channel=expected_units_by_channel,
        min_learn_amps=min_learn_amps,
        expected_modes_by_channel=expected_modes_by_channel,
        max_baseline_amps=max_baseline_amps,
    )
    return all_ok


def validate_loaded_baselines(
    raw_data,
    expected_units_by_channel: dict,
    min_learn_amps: float = 0.5,
    expected_modes_by_channel: dict = None,
    max_baseline_amps: float = 500.0,
) -> dict:
    """
    Validate a parsed baseline dict and return `{channel_name: {...}}`.

    Invalid entries, corrupt structures, or channels whose stored `units` or `mode`
    no longer match `config.py` are skipped with a clear `[WARN]` message.
    """
    _, valid = _validate_baselines_internal(
        raw_data,
        expected_units_by_channel=expected_units_by_channel,
        min_learn_amps=min_learn_amps,
        expected_modes_by_channel=expected_modes_by_channel,
        max_baseline_amps=max_baseline_amps,
    )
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


def is_valid_alert_queue_payload(raw_data) -> bool:
    """Validate persisted critical alert-queue JSON structure strictly."""
    if not isinstance(raw_data, dict):
        return False
    ver = raw_data.get("version")
    if isinstance(ver, bool) or ver != ALERT_QUEUE_SCHEMA_VERSION:
        return False
    items = raw_data.get("items")
    if not isinstance(items, list):
        return False
    for it in items:
        if not isinstance(it, dict):
            return False
        kind = it.get("kind")
        if kind not in ("sms", "call"):
            return False
        msg_kind = it.get("msg_kind")
        number = it.get("number")
        channel = it.get("channel")
        if not isinstance(msg_kind, str) or not msg_kind:
            return False
        if not isinstance(number, str) or not number:
            return False
        if not isinstance(channel, str) or not channel:
            return False
        if kind == "sms" and (not isinstance(it.get("msg"), str) or not it.get("msg")):
            return False
        prio = it.get("priority")
        if isinstance(prio, bool) or not isinstance(prio, int) or prio < 1 or prio > 3:
            return False
    return True


def build_alert_queue_payload(items: list) -> dict:
    """Serialize bounded critical SMS/call items into versioned JSON payload."""
    return {
        "version": ALERT_QUEUE_SCHEMA_VERSION,
        "items": list(items),
    }
