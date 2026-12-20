# Change Plan 2 — "Learned Baseline" Mode for Shared Wires

> **Status:** Approved with 4 safety conditions (implemented below).

---

## 1. Plain-English Summary

A single CT clamp channel ("Wire 1"–"Wire 4") may monitor a shared feeder cable powering **1, 2, or 3 aerators** (up to 4 sensors and 4 total aerators in the pond). Instead of manually calculating combined current thresholds whenever an aerator is added or removed, you turn all aerators on that wire **ON**, hold a **LEARN button (`GPIO25`) for 3 seconds**, and the ESP32 samples every enabled channel for **20 seconds**:
- If readings are stable (spread within `10%`) and `>= 0.5 A`, the median current becomes that wire's learned baseline $B$, saved safely to flash (`baselines.json` via atomic temp-file + rename).
- Per-aerator step size is $\text{unit} = B / \text{units}$.
- During monitoring, if filtered current $I$ drops below $B - 0.5 \cdot \text{unit}$ for 30 s, the device calculates how many aerators stopped ($\text{round}((B - I) / \text{unit})$, clamped to $1..\text{units}$) and sends an alert naming the wire and count (e.g., `"ALERT: Wire 1: 1 of 3 aerators stopped (11.8A, normal 15.6A). Pond1"`).
- If another aerator stops later, a new alert is sent (`2 of 3`); if one restarts while others stay off, a partial-recovery message is sent; if all return ($I \ge B - 0.3 \cdot \text{unit}$ for 10 s), full recovery is sent.
- If no valid baseline exists (fresh device or corrupt `baselines.json`), the channel falls back safely to the existing `config.py` thresholds.

---

## 2. Architecture & Design

### 2.1 Configuration (`config.py` & `core/monitor_config.py`)
- Global learning & storage settings in `config.py`:
  - `LEARN_BUTTON_PIN = 25` (`INPUT_PULLUP`, active-low to `GND`)
  - `LEARN_HOLD_SECONDS = 3`
  - `LEARN_SECONDS = 20`
  - `LEARN_STABILITY_PCT = 10.0` (accept iff `(max - min) / median * 100 <= 10.0`)
  - `MIN_LEARN_AMPS = 0.5`
  - `LEARN_SANITY_PCT = 40.0` (warn if `|unit - expected_unit_amps| / expected_unit_amps > 0.40`)
  - `BASELINE_FILE = "baselines.json"`
- Per-channel additions in `CHANNELS`:
  - `"units": 1` (`1..4`, default `1`; 4 aerators per wire is the practical maximum because $0.5 / 4 = 12.5\%$ leaves a narrow margin above a ~10–12% mains voltage sag)
  - `"degraded_fraction": 0.5` (fraction of one unit drop before alerting)
  - `"expected_unit_amps": None` (optional sanity-check float, e.g. `5.2`)
  - Existing `"run_on_amps"`, `"run_off_amps"`, `"normal_amps_hint"` remain as the automatic fallback when no baseline is learned, AND for `units == 1`, `run_off_amps` stays active as an extra stop check (whichever triggers first) so an unloaded motor is still caught.

### 2.2 Persistent Baseline Storage (`IBaselineStore` + `FlashBaselineStore`)
- **`IBaselineStore` (`core/interfaces.py`):** Abstract methods `load() -> dict` and `save(data: dict) -> bool` so `pytest` tests persistence & corruption using a `FakeBaselineStore` without touching disk.
- **`FlashBaselineStore` (`device/flash_baseline_store.py`):**
  - **Atomic save:** Writes JSON to `baselines.json.tmp`, closes/flushes, then renames `baselines.json.tmp -> baselines.json`.
  - **Boot validation:** Checks JSON format, schema version, numeric `baseline_amps >= MIN_LEARN_AMPS`, integer `units` in `1..4`, and verifies stored `units == config.py units` (stale baselines from an old `units` count are rejected with a warning). On missing or corrupt files, logs `[WARN]` and falls back to `config.py` thresholds.

### 2.3 Learn Workflow & Safety Conditions (`LearnManager` in `core/learn_manager.py`)
1. **Refusal guards:** Refuses to start learning if the device is `DISARMED` or if any enabled channel is in an alert (`STOP_PENDING`, `STOPPED_ALERTED`, `RECOVERY_PENDING`) or sensor fault state.
2. **Trigger & suspension:** Triggered when `GPIO25` is held LOW continuously for `LEARN_HOLD_SECONDS` (`3 s`). During the `20 s` window, normal alerts are suspended (pending batches cleared) and LED blinks in `"LEARNING"` mode while `WDT` and `notifier.tick()` keep running.
3. **Validation & Re-learn Confirmation (> 25% diff + `.bak`):**
   - Rejects if `< 3` samples, sensor fault, `median < MIN_LEARN_AMPS` (`0.5 A`), or spread `> LEARN_STABILITY_PCT` (`10%`).
   - If a valid old baseline exists and `|new_B - old_B| / old_B > 0.25`: does **not** overwrite yet; keeps old baseline active, sends `"New baseline X, old Y. Press LEARN again within 30 s to confirm"`, and only overwrites (after saving a `.bak` copy of the old `baselines.json`) if LEARN is pressed again within `30 s`.
4. **Boot warning (`units > 1` without baseline):** At boot, if an enabled channel has `units > 1` and no valid baseline, emits one SMS `"Wire N: no baseline learned. Press LEARN."` and displays `NO_BASE` in the Serial status line.
5. **Post-learn reset:** State machines for learned channels are cleanly reset (`RUNNING` on accept; cleared into active monitoring on reject/confirm) so learning never raises spurious alerts.

### 2.4 Learned-Baseline Detection Math (Per Channel)
Given learned baseline $B$ and `units` $\in \{1, 2, 3, 4\}$, let $\text{unit} = B / \text{units}$ and $I = \text{filtered\_amps}$ (median of 5):
- **Degraded threshold:** $I < B - 0.5 \cdot \text{unit}$ (10% voltage sag stays safely above this for `units <= 4`, since $0.5 / 4 = 12.5\%$).
- **Full recovery threshold:** $I \ge B - 0.3 \cdot \text{unit}$ (0.2×unit hysteresis band).
- **Stopped count:** `clamp(1, units, round((B - I) / unit))` when degraded; `0` when recovered.
- **Escalation (`stopped_count > alerted_count`):** Confirmed over `30 s` (`ALERT_DELAY_SECONDS`) -> updates `alerted_count` and sends `"ALERT: Wire 1: 2 of 3 aerators stopped (5.3A, normal 15.6A). Pond1"`.
- **Partial recovery (`0 < stopped_count < alerted_count`):** Confirmed with hysteresis (`I >= B - (alerted_count - 0.3) * unit` for `10 s` `RECOVERY_SECONDS`) -> updates `alerted_count` and sends `"OK: Wire 1: partial recovery, 1 of 3 still stopped (10.4A, normal 15.6A). Pond1"`.
- **Full recovery (`I >= B - 0.3 * unit` for `10 s`):** Returns to `RUNNING` and sends `"OK: Wire 1: all 3 aerators RUNNING again (15.5A, normal 15.6A). Was off X min. Pond1"`.
- **All messages** are strictly `< 160` ASCII characters and still route through `AlertBatcher` (`GROUP_WINDOW_SECONDS = 5`).

---

## 3. State Transition Table (Learned Baseline Mode + Learn Action)

*(Fallback mode without a learned baseline keeps the exact existing `docs/design.md` table.)*

| Current State | Event / Condition | Next State | Action & Counters |
|---------------|-------------------|------------|-------------------|
| *Any armed state* | Hold `LEARN` button (`GPIO25`) for `3 s` | `LEARNING` (global) | Pause normal alerts; collect `20` samples per enabled channel; LED fast learn blink. |
| `LEARNING` | `20 s` done; channel passes `>= 0.5 A` & spread `<= 10%` | `RUNNING` (that channel) | Save $B$ atomically to `baselines.json`; emit `"Learned Wire N: ..."` via Serial & SMS (+ >40% sanity warn if configured). |
| `LEARNING` | `20 s` done; channel rejected (low/unstable/fault) | Previous state (with existing baseline/fallback) | Log exact rejection reason; do not overwrite valid stored baseline. |
| `BOOT` (with baseline $B$) | `I >= B - 0.3 * unit` for 3 consecutive samples | `RUNNING` | Clear `boot_since_ms`; monitoring active. |
| `BOOT` (with baseline $B$) | `I < B - 0.5 * unit` & `alert_if_off_at_boot` & `BOOT_GRACE_MINUTES` elapsed | `STOPPED_ALERTED` | Set `alerted_count = clamp(1..units, round((B-I)/unit))`; send boot-off alert. |
| `RUNNING` (with baseline $B$) | `I < B - 0.5 * unit` | `STOP_PENDING` | `stop_since_ms = now`; start `30 s` timer. |
| `RUNNING` (with baseline $B$) | 10% voltage sag ($I = 0.9 B$, still $\ge B - 0.5 \cdot \text{unit}$) | `RUNNING` | No alert (stays inside safe margin). |
| `STOP_PENDING` | `I >= B - 0.3 * unit` before `30 s` | `RUNNING` | Clear `stop_since_ms`; cancel silently. |
| `STOP_PENDING` | `diff_ms >= 30,000 ms` while `I < B - 0.5 * unit` | `STOPPED_ALERTED` | Set `alerted_count = stopped_count`; send `"ALERT: Wire N: X of Y aerators stopped..."`. |
| `STOPPED_ALERTED` | `new_count > alerted_count` sustained for `30 s` | `STOPPED_ALERTED` | Escalate: `alerted_count = new_count`; reset `last_reminder_ms`; send new alert (`"2 of 3 stopped"`). |
| `STOPPED_ALERTED` | `0 < new_count < alerted_count` & `I >= B - (alerted_count - 0.3) * unit` for `10 s` | `STOPPED_ALERTED` | Partial recovery: `alerted_count = new_count`; send partial-recovery SMS. |
| `STOPPED_ALERTED` | `I >= B - 0.3 * unit` for 3 consecutive samples | `RECOVERY_PENDING` | `recovery_since_ms = now`. |
| `STOPPED_ALERTED` | `REMIND_EVERY_MINUTES` (10 min) elapsed & `reminders < 6` | `STOPPED_ALERTED` | Increment reminders; send reminder with current `X of Y` count. |
| `RECOVERY_PENDING` | `I < B - 0.5 * unit` before `10 s` | `STOPPED_ALERTED` | Clear `recovery_since_ms`; remain alerted. |
| `RECOVERY_PENDING` | `I >= B - 0.3 * unit` sustained `10 s` | `RUNNING` | Clear outage timers & `alerted_count`; send full recovery SMS. |
| *Any state* | Short press `ARM/DISARM` (`GPIO27`) | `DISARMED` / `BOOT` | Disarm clears timers/batches; re-arm enters `BOOT` (preserving stored baseline $B$). |

---

## 4. Files to Create or Change

| File | Action | Purpose |
|------|--------|---------|
| `.gitignore` | Edit | Ignore `baselines.json` and `baselines.json.tmp` |
| `config.py` | Edit | Add `LEARN_BUTTON_PIN=25`, `LEARN_HOLD_SECONDS=3`, `LEARN_SECONDS=20`, `LEARN_STABILITY_PCT=10.0`, `MIN_LEARN_AMPS=0.5`, `LEARN_SANITY_PCT=40.0`, `BASELINE_FILE="baselines.json"`, and per-channel `units`, `expected_unit_amps` |
| `core/interfaces.py` | Edit | Add `IBaselineStore` interface |
| `core/monitor_config.py` | Edit | Add `units`, `expected_unit_amps`, `baseline_amps` fields |
| `core/baseline_store.py` | Create | Pure-Python baseline JSON validation & schema helpers |
| `core/learn_manager.py` | Create | Pure-Python non-blocking 20 s learn state machine, stability/min/sanity checks, Serial+SMS reporting |
| `core/state_machine.py` | Edit | Support learned-baseline mode (`B`, `units`, `0.5*unit`/`0.3*unit` hysteresis, escalation, partial/full recovery) alongside fallback mode |
| `core/multi_channel.py` | Edit | Integrate `IBaselineStore` reload at boot, `apply_learned_baseline()`, and `LearnManager` |
| `device/flash_baseline_store.py` | Create | ESP32 flash JSON store with atomic temp-file write + rename + corrupt fallback |
| `device/button_handler.py` | Edit | Add non-blocking `poll_hold(hold_ms)` for 3-second `LEARN` button detection |
| `device/status_led.py` | Edit | Add `"LEARNING"` blink pattern |
| `main.py` | Edit | Wire `FlashBaselineStore`, `GPIO25` learn button (`3 s` hold), and `LearnManager` into cooperative loop |
| `diagram.json` | Edit | Add green/blue `LEARN` button on `GPIO25` alongside 4 pots, `GPIO27` button, `GPIO2` LED |
| `wokwi_flat/` | Regenerate | Run `py build_wokwi_flat.py` to include new modules & updated `diagram.json` |
| `tests/test_learned_baseline.py` | Create | Full learned-baseline, persistence, learn workflow, partial recovery, sag, and mutation tests |
| `README.md` + `docs/*` | Edit | Document similar-motor-size limitation, re-learning after changing `units`, `GPIO25` LEARN workflow, and updated test records |

---

## 5. Risks and Mitigations

| # | Risk | Impact | Mitigation |
|---|------|--------|------------|
| 1 | **Dissimilar motor sizes on one wire** (e.g., 2 HP + 0.5 HP) | Small motor stopping drops current by `< 0.5 * average_unit` and is missed | Document explicitly in `README.md`: motors on one shared wire must be similar in size (or split onto separate channels). |
| 2 | **Changing `units` in `config.py` without re-learning** | Old baseline divided by new `units` computes wrong `unit` and false alerts | Store `units` inside `baselines.json`; on boot, reject any channel whose stored `units != config units`, log a warning, and fall back to config thresholds until re-learned. |
| 3 | **Power loss mid-write to `baselines.json`** | Corrupt JSON file bricks boot | Write to `baselines.json.tmp` first then atomic `rename`; catch JSON/OS errors on load and fall back safely to config thresholds. |
| 4 | **Learning started while one aerator is accidentally OFF** | Wrong low baseline saved; stops missed later | Add optional `expected_unit_amps` sanity check (`> 40%` deviation warns immediately) and send `"Learned Wire N: ..."` SMS so the farmer sees the exact unit current. |
| 5 | **Floating/noisy `GPIO25` triggering accidental learn** | Baseline overwritten unexpectedly | Internal `PULL_UP` + require continuous `3 s` hold (`LEARN_HOLD_SECONDS = 3`) before starting `20 s` learning. |

---

## 6. Planned Test List (`tests/test_learned_baseline.py` + Existing 52 Tests)

1. **All 52 existing tests** continue to pass unchanged.
2. **Learn accepted & reported:** 20 s stable readings (`~15.6 A`, `units=3`) -> accepted, `B = 15.6`, `unit = 5.2`, saved to store, and `"Learned Wire 1: 15.6A for 3 aerators (5.2A each)"` sent.
3. **Learn optional sanity check:** `expected_unit_amps = 5.2`, learned `unit = 2.5` (> 40% off) -> warning logged & emitted.
4. **Learn rejected (unstable > 10% spread & too low < 0.5 A):** Rejected with clear reason; existing baseline untouched.
5. **Persistence & corrupt file fallback:** Save -> reload into fresh monitor restores baseline; missing or corrupt JSON or mismatched `units` logs warning and falls back to `config.py` thresholds without crashing.
6. **Units 1, 2, 3, and 4 accuracy:** Verify `stopped_count` and thresholds scale accurately for `units = 1, 2, 3, 4`.
7. **Escalation (1 of 3 stops, then 2nd stops):** First alert `"1 of 3 aerators stopped"`, later drop triggers `"2 of 3 aerators stopped"`.
8. **Partial recovery (2 of 3 -> 1 of 3) & full recovery (1 of 3 -> all 3):** Sends partial-recovery SMS after 10 s, then full recovery SMS after 10 s.
9. **10% voltage sag immunity:** With `units = 1, 2, 3, 4`, a 10% current drop stays above `B - 0.5 * unit` -> zero alerts.
10. **Boundary & mutation check on `0.5 * unit`:** Just above `B - 0.5 * unit` does not alert; just below `B - 0.5 * unit` alerts after 30 s; mutating `0.5` -> `0.6` or `<` -> `<=` fails dedicated boundary test (verified and reverted).
11. **Grouping & mixed events still work:** Multiple wires with learned baselines stopping within 5 s still batch into one SMS `< 160` ASCII chars.

---

Reply **"approved"** to proceed with implementing Change Plan 2.
