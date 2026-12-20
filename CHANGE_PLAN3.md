# Change Plan 3 — Faster Start, Learned Thresholds, Grouped Learn SMS & Overload Warning

> **Status:** Approved with 4 conditions (implemented below).

---

## 1. Plain-English Summary (Items 1–6 + Conditions 1–4)

1. **Fast Start (~3 s):** When in `BOOT` with an empty `MedianFilter` (at boot, re-arm, or post-learn), seed the filter with the first valid reading so `RUNNING` triggers in 3 consecutive readings (`~3 s`) instead of `~5 s`.
2. **Threshold Inheritance & Boot Log:** Per-channel `run_on_amps`, `run_off_amps`, and `normal_amps_hint` inherit global `config.py` values unless explicitly overridden in `CHANNELS`. Boot logs one line per channel showing the active values and `(global)` vs `(overridden)`.
3. **Baseline-Derived Thresholds:** With a valid learned baseline $B$ (`unit = B / units`), derive `RUN_ON = 0.50 * unit` and `RUN_OFF = 0.35 * unit` instead of fixed `config.py` values; keep fixed `RUN_OFF_AMPS` as an extra stop check **only** when `units == 1`.
4. **Stuck-in-`BOOT` Diagnostic:** If in `BOOT` for `> 30 s` while filtered current `> 0.3 A`, print once per minute `"Channel N: BOOT, current X.XA is below start level Y.YA"` and show `BOOT<Y.YA` in the Serial status line.
5. **2–3 A Motor Defaults (`config.py` & `README.md`):** `RUN_ON_AMPS = 1.5`, `RUN_OFF_AMPS = 1.0`, `NORMAL_AMPS_HINT = "2-3A"`, documenting that real values must be measured with a clamp meter.
6. **Grouped Learn SMS (No Truncation):** Keep per-wire Serial lines; send **ONE** grouped SMS when 2+ channels finish learning together, automatically splitting into multiple `<= 160` ASCII char messages if needed (never truncating silently).
7. **Overload Warning (Guard-Railed, Warning Only):** Only with a valid learned baseline (never while `LEARNING` or `DISARMED`): if filtered current stays `> 1.5 * B` (`OVERLOAD_FRACTION`) for `60 s` (`OVERLOAD_SECONDS`), send `"WARNING: Wire N current X.XA, normal Y.YA (overload?)"` (at most 1 SMS per wire per hour, capped at `OVERLOAD_MAX_REPEATS`), and send a recovery note when returning `< 1.3 * B`. Brief 6× start-up surges (e.g. 3 s) do not trigger.
8. **Read-Only Monitoring:** `README.md` and `docs/` explicitly state the device is read-only monitoring with zero motor control.

---

## 2. Files Changed

- `config.py`, `core/monitor_config.py`, `core/median_filter.py`
- `core/state_machine.py`, `core/learn_manager.py`, `core/multi_channel.py`, `core/alert_batcher.py`
- `README.md`, `docs/requirements.md`, `docs/design.md`, `docs/test-plan.md`, `docs/CHANGELOG.md`
- `tests/test_fast_start_and_overload.py` (plus regenerating `wokwi_flat/`)
